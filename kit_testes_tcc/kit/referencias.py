# -*- coding: utf-8 -*-
"""
referencias.py — os métodos contra os quais a programação genética (PG) é comparada.

Todos partem da MESMA expressão original (a tradução direta do SQL), usam o MESMO
modelo de custo e, exceto a heurística, as MESMAS regras de equivalência do otimizador.
Assim, a diferença de resultado entre eles mede a estratégia de busca, não as regras.

  heuristica_classica()  otimização heurística dos livros-texto (Silberschatz §16.4 /
                         slides de otimização): desmembrar σ, descer σ até as tabelas,
                         trocar σ(×) por ⋈, juntar primeiro as relações mais restritivas,
                         descer π. É determinística (sem sorteio). Objetivo 5.
  subida_de_encosta()    aplica sempre a reescrita imediata que mais baixa o custo, até
                         nenhuma baixar (ótimo local). Base de comparação adicional.
  busca_aleatoria()      passeios aleatórios pelas regras com o MESMO nº de avaliações
                         de custo da PG; guarda a melhor expressão vista. Base adicional.
  programacao_dinamica() algoritmo de otimizadores reais (System R, árvores bushy) com o
                         mesmo modelo de custo, seguido de subida de encosta. Dá o melhor
                         plano conhecido: a referência de "ótimo" para medir a que
                         distância a PG ficou.
"""
from __future__ import annotations

import random
import time


# ════════════════════════════════════════════════════════════════════════════════════
# Heurística clássica
# ════════════════════════════════════════════════════════════════════════════════════

class HeuristicaNaoAplica(Exception):
    """A consulta tem uma forma que a heurística clássica implementada aqui não trata
    (junção externa, subconsulta, operação de conjunto...)."""


def heuristica_classica(S, O, raiz, cat, passos=None):
    """Devolve a expressão heurística. Se `passos` for uma lista, recebe a descrição de
    cada passo aplicado (vai para o log)."""
    anota = (lambda m: passos.append(m)) if passos is not None else (lambda m: None)

    # 1) separa o "topo" (π, γ, δ, τ e σ do HAVING) do bloco de seleções/junções/produtos
    cadeia, n = [], raiz
    while isinstance(n, (S.Projection, S.Grouping, S.Selection, S.Distinct, S.Sort)):
        cadeia.append(n)
        n = n.child
    ult_gamma = max((i for i, x in enumerate(cadeia) if isinstance(x, S.Grouping)), default=-1)
    topo, conds = [], []
    for i, x in enumerate(cadeia):
        if isinstance(x, S.Selection) and i > ult_gamma:
            conds += O.conjuncoes(x.condition)          # WHERE: entra no bloco
        else:
            topo.append(x)                              # π, γ, δ, τ, HAVING: ficam no topo
    folhas = []

    def nome(i):
        f = folhas[i]
        return f.name if isinstance(f, (S.Rename, S.Relation)) else str(f)

    def walk(x):
        if O.eh_folha(x):
            folhas.append(x)
            return
        if isinstance(x, S.Join):
            if x.kind != "INNER" or x.using is not None:
                raise HeuristicaNaoAplica(f"junção {x.kind}{' USING' if x.using else ''}")
            if x.condition is not None:
                conds.extend(O.conjuncoes(x.condition))
        elif not isinstance(x, S.Product):
            raise HeuristicaNaoAplica(f"nó {type(x).__name__} dentro do bloco de junções")
        walk(x.left)
        walk(x.right)
    walk(n)
    anota(f"passo 1: {len(conds)} condições conjuntivas separadas; {len(folhas)} relações-base")

    def refs(c):
        out = set()
        for r in O.refs_rasas(c):
            m = [i for i, f in enumerate(folhas) if len(O.casar(r, O.esquema(f, cat))) == 1]
            if len(m) != 1:
                raise HeuristicaNaoAplica(f"referência {r} ambígua entre relações")
            out |= set(m)
        return frozenset(out)

    rc = [(c, refs(c)) for c in conds]
    constantes = [c for c, r in rc if not r]

    # 2) cada condição de uma tabela só desce até a tabela
    base = []
    for i, f in enumerate(folhas):
        loc = [c for c, r in rc if r == {i}]
        base.append(S.Selection(O.e_logico(loc), f) if loc else f)
        if loc:
            anota(f"passo 2: σ[{' ∧ '.join(S.fmt(c) for c in loc)}] desce até {nome(i)}")
    pend = [(c, r) for c, r in rc if len(r) > 1]

    # 3+4) junta primeiro as mais restritivas: começa pela relação (já filtrada) com menos
    # tuplas estimadas e, a cada passo, junta a relação ligada que dá o menor resultado
    resto = set(range(len(folhas)))
    atual_i = min(resto, key=lambda i: (O.estimar(base[i], cat).n, i))
    atual, dentro = base[atual_i], {atual_i}
    resto.discard(atual_i)
    anota(f"passo 4: começa por {nome(atual_i)} ({O.estimar(base[atual_i], cat).n:.4g} tuplas estimadas, a menor)")
    while resto:
        opcoes = []
        for i in sorted(resto):
            cs = [c for c, r in pend if r <= dentro | {i} and i in r]
            if not cs:
                continue
            cand = S.Join("INNER", O.e_logico(cs), None, atual, base[i])
            opcoes.append((O.estimar(cand, cat).n, i, cand, cs))
        if not opcoes:          # nenhuma relação ligada às já juntadas: produto com a menor
            i = min(resto, key=lambda i: (O.estimar(base[i], cat).n, i))
            opcoes = [(0, i, S.Product(atual, base[i]), [])]
        tup, i, atual, cs = min(opcoes, key=lambda o: (o[0], o[1]))
        anota(f"passo 3/4: junta {nome(i)} por "
              f"{' ∧ '.join(S.fmt(c) for c in cs) or '× (sem condição)'} → {tup:.4g} tuplas estimadas")
        pend = [(c, r) for c, r in pend if not any(c is x for x in cs)]
        dentro.add(i)
        resto.discard(i)
    if pend:
        atual = S.Selection(O.e_logico([c for c, _ in pend]), atual)
    if constantes:
        atual = S.Selection(O.e_logico(constantes), atual)
    for t in reversed(topo):
        atual = O.novo_no(t, child=atual)
    if not O.valido(atual, cat):
        raise HeuristicaNaoAplica("a expressão montada ficou inválida")

    # 5) desce projeções enquanto o custo cair (só regras de π do próprio otimizador)
    while True:
        c0, melhor = O.custo(atual, cat), None
        for nome, cam, novo in O.candidatos(atual, cat):
            if not nome.startswith(("π: push-down", "π: cascata", "π: projetar")):
                continue
            nova = O.substituir(atual, cam, novo)
            if O.valido(nova, cat) and O.custo(nova, cat) < c0 * (1 - 1e-12):
                if melhor is None or O.custo(nova, cat) < O.custo(melhor[0], cat):
                    melhor = (nova, nome)
        if melhor is None:
            return atual
        anota(f"passo 5: {melhor[1]} (custo {c0:.4g} → {O.custo(melhor[0], cat):.4g})")
        atual = melhor[0]


# ════════════════════════════════════════════════════════════════════════════════════
# Subida de encosta e busca aleatória
# ════════════════════════════════════════════════════════════════════════════════════

def subida_de_encosta(S, O, raiz, cat):
    """Descida mais íngreme sobre as mesmas regras. → (árvore, custo, passos, avaliações)"""
    atual = raiz
    c_atual, passos, aval = O.custo(atual, cat), 0, 0
    while True:
        melhor, c_melhor = None, c_atual
        for _, cam, novo in O.candidatos(atual, cat):
            nova = O.substituir(atual, cam, novo)
            if not O.valido(nova, cat):
                continue
            aval += 1
            c = O.custo(nova, cat)
            if c < c_melhor:
                melhor, c_melhor = nova, c
        if melhor is None:
            return atual, c_atual, passos, aval
        atual, c_atual, passos = melhor, c_melhor, passos + 1


def busca_aleatoria(S, O, raiz, cat, avaliacoes, max_len=12, semente=0):
    """Passeios aleatórios (de 1 a max_len regras) a partir da expressão original, até
    gastar `avaliacoes` avaliações de custo. → (árvore, custo)"""
    rng = random.Random(semente)
    melhor, c_melhor, aval = raiz, O.custo(raiz, cat), 0
    while aval < avaliacoes:
        atual = raiz
        for _ in range(rng.randint(1, max_len)):
            r = O.aplicar_passo(atual, cat, rng)
            if r is None:
                break
            atual = r[1]
            aval += 1
            c = O.custo(atual, cat)
            if c < c_melhor:
                melhor, c_melhor = atual, c
            if aval >= avaliacoes:
                break
    return melhor, c_melhor


# ════════════════════════════════════════════════════════════════════════════════════
# Referência de ótimo: programação dinâmica sobre a ordem das junções
# ════════════════════════════════════════════════════════════════════════════════════
# Por que não enumerar TODAS as expressões que as regras alcançam? Porque o espaço é
# enorme: já com 3 tabelas passa de 30 mil expressões distintas (variações na posição de
# cada σ e π, comutações etc.). Em vez disso usamos o algoritmo clássico de otimizadores
# reais (System R / Selinger), estendido para árvores "bushy": para cada SUBCONJUNTO de
# relações guarda-se a junção mais barata; o melhor plano de um conjunto é a melhor
# combinação de dois subconjuntos já resolvidos. Seleções ficam junto das relações e
# projeções acima de cada subconjunto, mantendo só os atributos ainda necessários.
# O custo de cada plano é calculado pelo MESMO modelo de custo do otimizador.
# Depois, uma subida de encosta com as regras do otimizador tenta melhorar o resultado.
# O que sai é o melhor plano conhecido dentro desse espaço: uma referência de "ótimo" para
# medir a que distância a PG ficou.

def _ref_txt(O, i, esq):
    a = esq[i]
    if O.casar(a.nome, esq) == [i]:
        return a.nome
    for q in sorted(a.quals, key=len):
        r = f"{q}.{a.nome}"
        if O.casar(r, esq) == [i]:
            return r
    return None


def _projeta(S, O, filho, refs, cat):
    """π dos atributos de `filho` citados em `refs` (ou o próprio filho, se não reduzir)."""
    esq = O.esquema(filho, cat)
    idx = sorted({i for r in refs for i in O.casar(r, esq)})
    if not idx or len(idx) >= len(esq):
        return filho
    nomes = [_ref_txt(O, i, esq) for i in idx]
    if None in nomes:
        return filho
    return S.Projection([S.SelectItem(S.Column(n)) for n in nomes], filho)


def programacao_dinamica(S, O, raiz, cat, max_relacoes=10, max_segundos=300.0):
    """→ {ok, motivo, arvore, custo, subconjuntos, planos_avaliados, segundos}"""
    t0 = time.perf_counter()
    cadeia, n = [], raiz
    while isinstance(n, (S.Projection, S.Grouping, S.Selection, S.Distinct, S.Sort)):
        cadeia.append(n)
        n = n.child
    ult_gamma = max((i for i, x in enumerate(cadeia) if isinstance(x, S.Grouping)), default=-1)
    topo, conds, folhas = [], [], []
    for i, x in enumerate(cadeia):
        if isinstance(x, S.Selection) and i > ult_gamma:
            conds += O.conjuncoes(x.condition)
        else:
            topo.append(x)

    def walk(x):
        if O.eh_folha(x):
            folhas.append(x)
            return
        if isinstance(x, S.Join):
            if x.kind != "INNER" or x.using is not None:
                raise HeuristicaNaoAplica(f"junção {x.kind}")
            if x.condition is not None:
                conds.extend(O.conjuncoes(x.condition))
        elif not isinstance(x, S.Product):
            raise HeuristicaNaoAplica(f"nó {type(x).__name__} no bloco de junções")
        walk(x.left)
        walk(x.right)
    try:
        walk(n)
    except HeuristicaNaoAplica as e:
        return {"ok": False, "motivo": str(e)}
    k = len(folhas)
    if k > max_relacoes:
        return {"ok": False, "motivo": f"{k} relações (limite {max_relacoes})"}

    def refs(c):
        out = set()
        for r in O.refs_rasas(c):
            m = [i for i, f in enumerate(folhas) if len(O.casar(r, O.esquema(f, cat))) == 1]
            if len(m) != 1:
                raise HeuristicaNaoAplica(f"referência {r} ambígua")
            out |= set(m)
        return out
    try:
        rc = [(c, sum(1 << i for i in refs(c))) for c in conds]
    except HeuristicaNaoAplica as e:
        return {"ok": False, "motivo": str(e)}

    # atributos que o topo (π, γ, HAVING, τ) precisa
    refs_topo, estrela = set(), False
    for t in topo:
        if isinstance(t, S.Projection):
            for it in t.items:
                if isinstance(it.expr, S.Star):
                    estrela = True
                else:
                    refs_topo |= O.refs_rasas(it.expr)
        elif isinstance(t, S.Grouping):
            for g in t.group_by:
                refs_topo |= O.refs_rasas(g)
            for f, _ in t.aggregates:
                for a in f.args:
                    if not isinstance(a, S.Star):
                        refs_topo |= O.refs_rasas(a)
        elif isinstance(t, S.Selection):
            refs_topo |= O.refs_rasas(t.condition)
        elif isinstance(t, S.Sort):
            for kk in t.keys:
                refs_topo |= O.refs_rasas(kk.expr)
    tudo = (1 << k) - 1
    constantes = [c for c, m in rc if m == 0]
    for c in constantes:
        refs_topo |= O.refs_rasas(c)

    def necessarios(X):
        """Atributos que ainda serão usados acima do subconjunto X."""
        r = set(refs_topo)
        for c, m in rc:
            if m & X and m & ~X & tudo:          # condição que liga X a relações de fora
                r |= O.refs_rasas(c)
        return r

    melhor, avaliados = {}, 0
    for i, f in enumerate(folhas):
        loc = [c for c, m in rc if m == 1 << i]
        no = S.Selection(O.e_logico(loc), f) if loc else f
        melhor[1 << i] = no if estrela else _projeta(S, O, no, necessarios(1 << i), cat)
    for tam in range(2, k + 1):
        for X in range(1, tudo + 1):
            if bin(X).count("1") != tam:
                continue
            if time.perf_counter() - t0 > max_segundos:
                return {"ok": False, "motivo": f"tempo limite de {max_segundos:.0f} s"}
            baixo = X & -X
            A = (X - 1) & X
            cands = []
            while A:
                B = X & ~A
                if A & baixo and B:                      # cada divisão {A, B} uma vez só
                    cs = [c for c, m in rc if m & ~X == 0 and m & A and m & B]
                    l, r = melhor[A], melhor[B]
                    no = S.Join("INNER", O.e_logico(cs), None, l, r) if cs else S.Product(l, r)
                    if X != tudo and not estrela:
                        no = _projeta(S, O, no, necessarios(X), cat)
                    avaliados += 1
                    cands.append((O.custo(no, cat), avaliados, no))
                A = (A - 1) & X
            melhor[X] = min(cands, key=lambda t: (t[0], t[1]))[2]
    atual = melhor[tudo]
    if constantes:
        atual = S.Selection(O.e_logico(constantes), atual)
    for t in reversed(topo):
        atual = O.novo_no(t, child=atual)
    if not O.valido(atual, cat):
        return {"ok": False, "motivo": "plano montado ficou inválido"}
    c_pd = O.custo(atual, cat)
    pol, c_pol, passos, _ = subida_de_encosta(S, O, atual, cat)
    return {"ok": True, "arvore": pol, "custo": c_pol, "custo_antes_encosta": c_pd,
            "passos_encosta": passos, "subconjuntos": len(melhor), "planos_avaliados": avaliados,
            "segundos": time.perf_counter() - t0}
