# -*- coding: utf-8 -*-
"""
medidas.py — como cada número da bateria é calculado.

  decompor()        abre uma expressão nó a nó: tuplas estimadas, blocos, custo que o nó
                    acrescenta e a fórmula usada. Daqui saem o custo por tipo de operador,
                    o nº de produtos cartesianos, o maior resultado intermediário etc.
  q_erro()          erro de uma estimativa de cardinalidade.
  resumo()          mediana, quartis, mínimo e máximo de uma lista.
  wilcoxon()        teste de Wilcoxon pareado (exato), para dizer se uma diferença entre
                    dois métodos é estatisticamente significativa.
  convergencia()    em que geração e com quantas avaliações o melhor custo apareceu.

Todas as medidas de custo vêm do MODELO DE CUSTO DO PRÓPRIO OTIMIZADOR (O.estimar), com
as estatísticas do catálogo. Este módulo não estima nada por conta própria: só organiza
o que o otimizador calcula, para poder ser explicado no texto.
"""
from __future__ import annotations

import math
import statistics as st
from collections import Counter

from .comum import fmt_p, num


# ════════════════════════════════════════════════════════════════════════════════════
# Decomposição de uma expressão, operador por operador
# ════════════════════════════════════════════════════════════════════════════════════

def tipo_no(S, O, n):
    if O.eh_folha(n):
        return "relação"
    return {"Selection": "σ", "Projection": "π", "Product": "×", "Join": "⋈", "Grouping": "γ",
            "Distinct": "δ", "Sort": "τ", "SetOp": "∪∩−", "Rename": "ρ"}.get(type(n).__name__, type(n).__name__)


def rotulo_no(S, O, n):
    f = S.fmt
    if isinstance(n, S.Relation):
        return n.name
    if isinstance(n, S.Rename):
        return f"{n.child.name} AS {n.name}" if isinstance(n.child, S.Relation) else f"ρ {n.name}"
    if isinstance(n, S.Selection):
        return "σ " + f(n.condition)
    if isinstance(n, S.Projection):
        return "π " + ", ".join(f(it.expr) for it in n.items)
    if isinstance(n, S.Product):
        return "×"
    if isinstance(n, S.Join):
        return "⋈ " + (f(n.condition) if n.condition is not None else n.kind)
    if isinstance(n, S.Grouping):
        return "γ " + ", ".join(f(x) for x in n.group_by)
    if isinstance(n, S.Distinct):
        return "δ"
    if isinstance(n, S.Sort):
        return "τ"
    return type(n).__name__


def _formula(S, O, n, cat, e, filhos_est):
    """Texto da fórmula do modelo de custo aplicada a este nó (para o TCC poder mostrar
    a conta de uma consulta inteira). Reproduz as regras do otimizador_ra.estimar."""
    t = tipo_no(S, O, n)
    ncols = len(O.esquema(n, cat))
    if t == "relação":
        return f"n_r = {num(e.n)} (catálogo); b_r = n·{ncols} atrib·{cat.bpa} B / {cat.bloco} B = {num(O.blocos(e.n, ncols, cat))} blocos lidos"
    if t == "σ":
        f = filhos_est[0]
        sel = e.n / f.n if f.n else 0
        return f"n = n_filho × sel(θ) = {num(f.n)} × {num(sel, 6)} = {num(e.n)}; em pipeline (custo 0)"
    if t in ("π", "ρ"):
        return "em pipeline: não muda nº de tuplas nem custo"
    if t in ("⋈", "×"):
        l, r = filhos_est
        bl = O.blocos(l.n, len(O.esquema(n.left, cat)), cat)
        br = O.blocos(r.n, len(O.esquema(n.right, cat)), cat)
        sel = e.n / (l.n * r.n) if l.n * r.n else 0
        bs = O.blocos(e.n, ncols, cat)
        local = e.custo - l.custo - r.custo
        alg = local - bs
        nome = "hash join 2(b_l+b_r)" if abs(alg - 2 * (bl + br)) < 1e-6 * max(1, alg) else "laço aninhado por blocos b_l·b_r+b_l"
        return (f"n = {num(l.n)} × {num(r.n)} × sel = {num(e.n)} (sel = {num(sel, 8)}); "
                f"{nome} = {num(alg)} + materializar {num(bs)} blocos")
    if t in ("γ", "δ", "τ"):
        return f"ordenação externa 2·b·log2(b); n = {num(e.n)}"
    return ""


def decompor(S, O, raiz, cat):
    """Lista os nós em pós-ordem (folhas primeiro) e um resumo da expressão.

    Para cada nó: profundidade, tipo, operador, tuplas e blocos estimados, o custo que o
    PRÓPRIO nó acrescenta (custo do nó − custo dos filhos) e a fórmula usada.

    Resumo:
      custo ......................... custo estimado total (acessos a bloco) = aptidão
      nos, altura ................... tamanho da árvore (2º critério da aptidão)
      produtos_cartesianos, juncoes . quantos × e ⋈ a expressão tem
      tuplas_intermediarias ......... soma das tuplas de todos os resultados intermediários
      maior_intermediario ........... o maior desses resultados
      condicoes_sobre_relacoes_base . condições de σ aplicadas direto numa tabela
                                      (heurística "selecionar o mais cedo possível")
      custo_por_tipo ................ quanto do custo vem de cada tipo de operador
    """
    nos, contador = [], [0]

    def visita(n, prof):
        pre = contador[0]                       # posição em pré-ordem (raiz, esquerda, direita)
        contador[0] += 1
        for _, f in O.filhos(n):
            visita(f, prof + 1)
        e = O.estimar(n, cat)
        fe = [O.estimar(f, cat) for _, f in O.filhos(n)]
        local = e.custo - sum(x.custo for x in fe)
        nos.append({"pre_ordem": pre, "profundidade": prof, "tipo": tipo_no(S, O, n), "operador": rotulo_no(S, O, n),
                    "tuplas": e.n, "colunas": len(O.esquema(n, cat)),
                    "blocos": O.blocos(e.n, len(O.esquema(n, cat)), cat), "custo_local": local,
                    "custo_acumulado": e.custo, "formula": _formula(S, O, n, cat, e, fe)})
    visita(raiz, 0)

    internos = [x for x in nos[:-1] if x["tipo"] != "relação"]
    conj_folha = conj_total = 0
    for _, n in O.nos(raiz):
        if isinstance(n, S.Selection):
            k = len(O.conjuncoes(n.condition))
            conj_total += k
            if O.eh_folha(n.child):
                conj_folha += k
        elif isinstance(n, S.Join) and n.condition is not None:
            conj_total += len(O.conjuncoes(n.condition))
    por_tipo = Counter()
    for x in nos:
        por_tipo[x["tipo"]] += x["custo_local"]
    resumo_ = {
        "custo": O.custo(raiz, cat), "nos": O.tamanho(raiz),
        "altura": max(x["profundidade"] for x in nos) + 1,
        "produtos_cartesianos": sum(x["tipo"] == "×" for x in nos),
        "juncoes": sum(x["tipo"] == "⋈" for x in nos),
        "selecoes": sum(x["tipo"] == "σ" for x in nos),
        "projecoes": sum(x["tipo"] == "π" for x in nos),
        "tuplas_resultado": nos[-1]["tuplas"],
        "tuplas_intermediarias": sum(x["tuplas"] for x in internos),
        "blocos_intermediarios": sum(x["blocos"] for x in internos),
        "maior_intermediario": max((x["tuplas"] for x in internos), default=0.0),
        "condicoes_total": conj_total, "condicoes_sobre_relacoes_base": conj_folha,
        "custo_por_tipo": dict(por_tipo),
    }
    return resumo_, nos


def tabela_operadores(nos):
    """Linhas prontas para Registro.tabela() a partir da decomposição."""
    out = []
    for x in sorted(nos, key=lambda x: x["pre_ordem"]):    # raiz primeiro, filho esquerdo antes do direito
        op = "  " * x["profundidade"] + x["operador"]
        out.append([op[:70], num(x["tuplas"]), num(x["blocos"]), num(x["custo_local"])])
    return out


def frase_resumo(r):
    return (f"custo {num(r['custo'])} | {r['produtos_cartesianos']} ×, {r['juncoes']} ⋈ | "
            f"maior intermediário {num(r['maior_intermediario'])} tuplas | "
            f"condições direto nas tabelas {r['condicoes_sobre_relacoes_base']}/{r['condicoes_total']}")


# ════════════════════════════════════════════════════════════════════════════════════
# Estatística
# ════════════════════════════════════════════════════════════════════════════════════

def q_erro(estimado, real):
    """q-erro = max(est/real, real/est), com 1 tupla como piso (evita divisão por zero).
    1 = estimativa exata; 10 = errou por um fator de 10 (para mais ou para menos)."""
    e, r = max(float(estimado), 1.0), max(float(real), 1.0)
    return max(e / r, r / e)


def quartis(xs):
    xs = sorted(xs)
    if len(xs) < 2:
        return (xs[0], xs[0]) if xs else (None, None)
    q = st.quantiles(xs, n=4, method="inclusive")
    return q[0], q[2]


def resumo(xs):
    xs = [float(x) for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    q1, q3 = quartis(xs)
    return {"n": len(xs), "mediana": st.median(xs), "media": st.mean(xs), "min": min(xs), "max": max(xs),
            "q1": q1, "q3": q3, "desvio": st.pstdev(xs) if len(xs) > 1 else 0.0}


def media_geometrica(xs):
    xs = [x for x in xs if x and x > 0]
    return math.exp(sum(math.log(x) for x in xs) / len(xs)) if xs else None


def wilcoxon(a, b, tol=1e-9, nome_a="o primeiro método", nome_b="o segundo método"):
    """Teste de postos sinalizados de Wilcoxon, pareado e bilateral, com p-valor EXATO.

    a[i] e b[i] são os custos de dois métodos na mesma consulta i. Compara-se log(a/b),
    porque os custos variam de 10^2 a 10^12 entre consultas e o que importa é a razão.
    Pares empatados (diferença relativa < tol) saem do teste, como manda o método.

    Devolve {n_pares, n_usados, a_melhor, empates, b_melhor, W+, W-, p, conclusao}.
    O p-valor exato vem da distribuição de W sob H0 (sinais equiprováveis), calculada
    por programação dinâmica sobre os postos (com empates de posto tratados em meio-posto).
    """
    d = []
    for x, y in zip(a, b):
        if x is None or y is None:
            continue
        x, y = max(float(x), 1e-12), max(float(y), 1e-12)
        d.append(math.log(x / y))
    n_pares = len(d)
    usados = [x for x in d if abs(x) > tol]
    a_melhor = sum(1 for x in usados if x < 0)
    b_melhor = sum(1 for x in usados if x > 0)
    res = {"n_pares": n_pares, "n_usados": len(usados), "a_melhor": a_melhor, "b_melhor": b_melhor,
           "empates": n_pares - len(usados)}
    if not usados:
        res.update({"W+": 0, "W-": 0, "p": 1.0,
                    "conclusao": "todos os pares empatados: não há diferença a testar"})
        return res
    # postos de |d| com empates → média dos postos (multiplicados por 2 para ficarem inteiros)
    ordem = sorted(range(len(usados)), key=lambda i: abs(usados[i]))
    postos2 = [0] * len(usados)
    i = 0
    while i < len(ordem):
        j = i
        while j + 1 < len(ordem) and abs(abs(usados[ordem[j + 1]]) - abs(usados[ordem[i]])) <= tol:
            j += 1
        p2 = (i + 1) + (j + 1)                    # 2 × média dos postos i+1..j+1
        for k in range(i, j + 1):
            postos2[ordem[k]] = p2
        i = j + 1
    wp2 = sum(p for p, x in zip(postos2, usados) if x > 0)
    total2 = sum(postos2)
    # distribuição exata de W+ (em meios-postos) sob H0
    dist = {0: 1}
    for p in postos2:
        novo = dict(dist)
        for s, c in dist.items():
            novo[s + p] = novo.get(s + p, 0) + c
        dist = novo
    tot = 2 ** len(postos2)
    w_min2 = min(wp2, total2 - wp2)
    p = min(1.0, 2 * sum(c for s, c in dist.items() if s <= w_min2) / tot)
    res.update({"W+": wp2 / 2, "W-": (total2 - wp2) / 2, "p": p})
    if p < 0.05:
        quem = nome_a if wp2 < total2 - wp2 else nome_b
        res["conclusao"] = f"diferença significativa a 5% (p = {fmt_p(p)}): {quem} tem custos menores"
    else:
        res["conclusao"] = f"sem diferença significativa a 5% (p = {fmt_p(p)})"
    return res


# ════════════════════════════════════════════════════════════════════════════════════
# Convergência do algoritmo genético
# ════════════════════════════════════════════════════════════════════════════════════

def convergencia(logbook, rel=1e-9):
    """A partir do logbook do DEAP (uma linha por geração, com 'min' e 'nevals'):

      geracao_do_melhor ....... primeira geração em que o custo mínimo final apareceu
      avaliacoes_ate_melhor ... avaliações de aptidão gastas até essa geração (inclusive)
      avaliacoes_total ........ avaliações gastas na execução inteira
      geracao_95 .............. primeira geração com 95% da redução final já obtida
                                (redução = custo da geração 0 − custo da geração g)
    """
    mins = logbook.select("min")
    nevals = logbook.select("nevals")
    final = mins[-1]
    g_melhor = next(i for i, v in enumerate(mins) if v <= final * (1 + rel))
    total_red = mins[0] - final
    alvo = mins[0] - 0.95 * total_red
    g95 = next(i for i, v in enumerate(mins) if v <= alvo * (1 + rel)) if total_red > 0 else 0
    acum = 0
    aval_ate = None
    for i, v in enumerate(nevals):
        acum += v or 0
        if i == g_melhor:
            aval_ate = acum
    return {"geracao_do_melhor": g_melhor, "geracao_95": g95, "avaliacoes_ate_melhor": aval_ate,
            "avaliacoes_total": acum, "min_por_geracao": mins, "media_por_geracao": logbook.select("média"),
            "avaliacoes_por_geracao": nevals}
