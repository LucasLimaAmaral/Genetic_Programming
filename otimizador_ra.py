#!/usr/bin/env python3
"""
otimizador_ra.py — Otimizador de consultas por Programação Genética (DEAP)
que só explora expressões EQUIVALENTES à consulta original.

Ideia
-----
Cada indivíduo é uma árvore de álgebra relacional (os próprios nós do
sql2ra.py). A população nasce da árvore traduzida da consulta SQL e só
evolui por operadores que preservam a equivalência:

  • MUTAÇÃO = aplicar uma (ou algumas) regras de equivalência dos slides
    num nó escolhido ao acaso: cascata/comutatividade de σ, σθ(E1×E2) =
    E1⋈θE2, comutatividade e associatividade de ⋈, push-down de σ (inclusive
    através de π, ρ, γ, δ, τ, ∪, ∩, −), push-down e cascata de π, etc.
    As regras inversas também existem, para a busca poder "voltar atrás".
  • CRUZAMENTO = trocar entre dois indivíduos subárvores comprovadamente
    equivalentes (mesmas relações-base, mesmo conjunto de predicados já
    aplicados e mesmos atributos de saída — numa subárvore σ-π-⋈ isso
    determina o resultado).

Como nenhum operador quebra a equivalência, todo indivíduo de toda geração
computa o mesmo resultado que a consulta original; a evolução só procura a
forma mais barata segundo um modelo de custo baseado nas estatísticas do
catálogo (nº de tuplas n_r, valores distintos V(A,r), largura das tuplas),
como na otimização baseada em custo dos slides.

Por que não usar deap.gp.PrimitiveTree? Os operadores padrão de PG
(geração aleatória de árvores, mutUniform, cxOnePoint) produzem programas
arbitrários, que em geral NÃO são equivalentes à consulta. Aqui usamos o
motor evolutivo do DEAP (creator, Toolbox, seleção, HallOfFame,
Statistics, eaMuPlusLambda) com indivíduos que são árvores de AR e
operadores genéticos que são as regras de equivalência.

Como rede de segurança, o resultado final é executado contra a consulta
original em dezenas de bancos de dados aleatórios (semântica de
multiconjunto, com NULLs), e `--testar` exercita cada regra isoladamente.
Os bancos são DIRIGIDOS pela consulta (seção 9): colunas que participam de
junções recebem chaves de um domínio pequeno, para casarem com frequência;
colunas com filtro recebem o literal do filtro (ou um vizinho) em metade das
linhas; e, em 3 de cada 4 bancos, cada tabela da consulta ganha uma linha
"testemunha" que satisfaz junções e filtros, e o banco é sorteado de novo até
a consulta original devolver alguma linha. Assim a comparação testa
resultados de verdade, e não "vazio = vazio". O relatório informa quantos
bancos tiveram resultado não vazio.

Uso
---
    python otimizador_ra.py "SELECT ..."                  # catálogo de exemplo
    python otimizador_ra.py --catalogo cat.json "SELECT ..."
    python otimizador_ra.py --sql "SELECT ..."            # + SQL executável do resultado
    python otimizador_ra.py --saida-sql otimizada.sql "SELECT ..."
    python otimizador_ra.py --exemplos                    # consultas dos slides
    python otimizador_ra.py --testar                      # testa as regras

    from otimizador_ra import otimizar, Catalogo
    cat = Catalogo({"aluno": {"linhas": 5000, "colunas": {"id": 5000, "curso": 10}}})
    res = otimizar("SELECT ...", cat, semente=42)
    print(res.relatorio())
    res.otimizada            # nó raiz (sql2ra.RANode) da melhor expressão

Formato do catálogo (JSON ou dict):
    {"tabelas": {
        "aluno": {"linhas": 5000,
                  "colunas": {"id": 5000, "nome": 4500, "curso": 10}}},
     "bytes_por_atributo": 8, "tamanho_bloco": 4096}
    Em "colunas", o número é V(A,r) (valores distintos). Também aceita uma
    lista de nomes de colunas (V padrão = linhas/5).
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import random
import re
import sys
from collections import Counter
from dataclasses import dataclass, fields, is_dataclass

try:
    from deap import algorithms, base, creator, tools
except ImportError:                                   # pragma: no cover
    sys.exit("Este otimizador precisa do DEAP:  pip install deap")

import sql2ra as S
from sql2ra import (BinaryNode, BinOp, Between, Column, Distinct, Exists, Func,
                    Grouping, InList, InSubquery, IsNull, Join, Literal, Product,
                    Projection, RANode, Relation, Rename, SelectItem, Selection,
                    SetOp, Sort, Star, SubqueryExpr, UnaryNode, UnaryOp, fmt, to_ra)


class ErroOtimizador(Exception):
    """Consulta ou catálogo que o otimizador não consegue tratar."""


class _NaoAplica(Exception):
    """A regra não se aplica a este nó."""


# ═══════════════════════════════════════════════════════════════════════
# 1. Catálogo (estatísticas usadas no modelo de custo)
# ═══════════════════════════════════════════════════════════════════════

class Catalogo:
    def __init__(self, tabelas: dict, bytes_por_atributo: int = 8, tamanho_bloco: int = 4096):
        self.bpa = bytes_por_atributo
        self.bloco = tamanho_bloco
        self.tabelas = {}
        for nome, info in tabelas.items():
            linhas = max(1, int(info.get("linhas", 1000)))
            cols = info["colunas"]
            if isinstance(cols, (list, tuple)):
                cols = {c: max(1, linhas // 5) for c in cols}
            cols = {c: max(1, min(int(v), linhas)) for c, v in cols.items()}
            self.tabelas[nome.lower()] = (nome, linhas, cols)

    @classmethod
    def de_dict(cls, d: dict) -> "Catalogo":
        if "tabelas" in d:
            return cls(d["tabelas"], d.get("bytes_por_atributo", 8), d.get("tamanho_bloco", 4096))
        return cls(d)

    @classmethod
    def de_json(cls, caminho: str) -> "Catalogo":
        with open(caminho, encoding="utf-8") as f:
            return cls.de_dict(json.load(f))

    def chave(self, nome: str) -> str:
        k = nome.lower()
        if k not in self.tabelas:
            k = k.split(".")[-1]
        if k not in self.tabelas:
            raise ErroOtimizador(f"Tabela {nome!r} não está no catálogo "
                                 f"(disponíveis: {', '.join(sorted(self.tabelas))})")
        return k

    def tabela(self, nome: str):
        return self.tabelas[self.chave(nome)]


# Catálogo de exemplo: banco dos slides (Silberschatz) + escola do sql2ra.py
CATALOGO_EXEMPLO = Catalogo({
    "agencia":     {"linhas": 50,    "colunas": {"nome_agencia": 50, "cidade_agencia": 10, "ativos": 50}},
    "conta":       {"linhas": 10000, "colunas": {"numero_conta": 10000, "nome_agencia": 50, "saldo": 2000}},
    "depositante": {"linhas": 12000, "colunas": {"nome_cliente": 8000, "numero_conta": 10000}},
    "cliente":     {"linhas": 8000,  "colunas": {"nome_cliente": 8000, "rua_cliente": 3000, "cidade_cliente": 200}},
    "aluno":       {"linhas": 5000,  "colunas": {"id": 5000, "nome": 4500, "idade": 40, "curso": 10}},
    "matricula":   {"linhas": 40000, "colunas": {"aluno_id": 5000, "disc_id": 300, "nota": 11}},
    "disciplina":  {"linhas": 300,   "colunas": {"id": 300, "titulo": 300, "creditos": 6, "prof_id": 100}},
    "professor":   {"linhas": 100,   "colunas": {"id": 100, "nome": 100}},
    "funcionario": {"linhas": 2000,  "colunas": {"id": 2000, "nome": 1900, "salario": 800, "dept": 20}},
})


# ═══════════════════════════════════════════════════════════════════════
# 2. Esquemas: quais atributos saem de cada nó
# ═══════════════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class Attr:
    nome: str
    quals: frozenset = frozenset()     # qualificadores válidos: tabela/alias

    def __repr__(self):
        return f"{'/'.join(sorted(self.quals))}.{self.nome}" if self.quals else self.nome


def compat(a: Attr, b: Attr) -> bool:
    """Mesmo atributo, visto em escopos diferentes (ex.: antes/depois de ⋈ natural)."""
    return a.nome == b.nome and (a.quals <= b.quals or b.quals <= a.quals)


def casar(ref: str, esq) -> list:
    """Índices dos atributos de `esq` aos quais a referência `ref` se refere."""
    idx = [i for i, a in enumerate(esq) if a.nome == ref]
    if idx or "." not in ref:
        return idx
    q, n = ref.rsplit(".", 1)
    return [i for i, a in enumerate(esq) if a.nome == n and q in a.quals]


def _ref(i: int, esq) -> str:
    """Texto mais curto que referencia, sem ambiguidade, o atributo i de esq."""
    a = esq[i]
    if casar(a.nome, esq) == [i]:
        return a.nome
    for q in sorted(a.quals, key=len):
        r = f"{q}.{a.nome}"
        if casar(r, esq) == [i]:
            return r
    raise _NaoAplica


def eh_folha(n) -> bool:
    return isinstance(n, Relation) or (isinstance(n, Rename) and isinstance(n.child, Relation))


def filhos(n):
    if eh_folha(n):
        return []
    if isinstance(n, UnaryNode):
        return [("child", n.child)]
    if isinstance(n, BinaryNode):
        return [("left", n.left), ("right", n.right)]
    return []


def _cache(n, chave, cat, func):
    c = n.__dict__.get(chave)
    if c is not None and c[0] == id(cat):
        return c[1]
    v = func(n, cat)
    n.__dict__[chave] = (id(cat), v)
    return v


def novo_no(n, **mud):
    """Cópia rasa de um nó com campos alterados (as árvores são imutáveis por convenção)."""
    c = copy.copy(n)
    for k in ("_esq", "_est", "_sig", "_perfil"):
        c.__dict__.pop(k, None)
    for k, v in mud.items():
        setattr(c, k, v)
    return c


def _comuns(n, l, r):
    """Nomes de atributos igualados por ⋈ natural / USING (None para θ-junções)."""
    if isinstance(n, Join) and n.kind == "NATURAL":
        nomes_r = {b.nome for b in r}
        return list(dict.fromkeys(a.nome for a in l if a.nome in nomes_r))
    if isinstance(n, Join) and n.using:
        return list(n.using)
    return None


def _plano_mescla(l, r, comuns):
    """Como as colunas de l e r se combinam num ⋈ natural/USING: lista de (i, j)."""
    plano, usados = [], set()
    for i, a in enumerate(l):
        j = None
        if a.nome in comuns:
            j = next((j for j, b in enumerate(r) if b.nome == a.nome), None)
            if j is not None:
                usados.add(j)
        plano.append((i, j))
    plano += [(None, j) for j in range(len(r)) if j not in usados]
    return plano


def esquema(n, cat):
    return _cache(n, "_esq", cat, _esquema)


def _esquema(n, cat):
    if isinstance(n, Relation):
        _, _, cols = cat.tabela(n.name)
        q = frozenset({n.name, n.name.split(".")[-1]})
        return [Attr(c, q) for c in cols]
    if isinstance(n, Rename):
        return [Attr(a.nome, frozenset({n.name})) for a in esquema(n.child, cat)]
    if isinstance(n, (Selection, Distinct, Sort)):
        return esquema(n.child, cat)
    if isinstance(n, Projection):
        ce, out = esquema(n.child, cat), []
        for it in n.items:
            ex = it.expr
            if isinstance(ex, Star):
                out += [a for a in ce if ex.table is None or ex.table in a.quals]
            elif isinstance(ex, Column) and (it.alias is None or it.alias == ex.name):
                m = casar(ex.name, ce)
                out.append(ce[m[0]] if m else Attr(ex.name))
            else:
                out.append(Attr(it.alias or fmt(ex)))
        return out
    if isinstance(n, Grouping):
        ce, out = esquema(n.child, cat), []
        for g in n.group_by:
            m = casar(g.name, ce) if isinstance(g, Column) else []
            out.append(ce[m[0]] if m else Attr(fmt(g)))
        out += [Attr(alias or fmt(f)) for f, alias in n.aggregates]
        return out
    if isinstance(n, Product):
        return esquema(n.left, cat) + esquema(n.right, cat)
    if isinstance(n, Join):
        l, r = esquema(n.left, cat), esquema(n.right, cat)
        comuns = _comuns(n, l, r)
        if comuns is None:
            return l + r
        out = []
        for i, j in _plano_mescla(l, r, comuns):
            if i is not None and j is not None:
                out.append(Attr(l[i].nome, l[i].quals | r[j].quals))
            else:
                out.append(l[i] if i is not None else r[j])
        return out
    if isinstance(n, SetOp):
        return esquema(n.left, cat)
    raise ErroOtimizador(f"Nó não suportado: {type(n).__name__}")


# ═══════════════════════════════════════════════════════════════════════
# 3. Utilitários de expressões
# ═══════════════════════════════════════════════════════════════════════

COMPARACOES = {"=", "<>", "<", ">", "<=", ">="}


def conjuncoes(c):
    if isinstance(c, BinOp) and c.op == "AND":
        return conjuncoes(c.left) + conjuncoes(c.right)
    return [c]


def e_logico(cs):
    r = cs[0]
    for c in cs[1:]:
        r = BinOp("AND", r, c)
    return r


def _percorre(o):
    """Caminha por qualquer AST (inclusive subconsultas) — dataclasses e listas."""
    yield o
    if is_dataclass(o) and not isinstance(o, type):
        for f in fields(o):
            yield from _percorre(getattr(o, f.name))
    elif isinstance(o, (list, tuple)):
        for x in o:
            yield from _percorre(x)


def refs_rasas(e, out=None):
    """Colunas referenciadas pela expressão, sem entrar em subconsultas."""
    out = set() if out is None else out
    if isinstance(e, Column):
        out.add(e.name)
    for c in S._expr_children(e):
        refs_rasas(c, out)
    return out


def refs_profundas(e):
    return {x.name for x in _percorre(e) if isinstance(x, Column)}


def opaca(e) -> bool:
    """Predicado com subconsulta (pode ser correlacionada): não é movido entre escopos."""
    return any(isinstance(x, (Exists, InSubquery, SubqueryExpr)) for x in _percorre(e))


def tem_agregacao(e) -> bool:
    return any(S._is_agg(x) for x in _percorre(e))


def subst(e, f):
    """Reconstrói a expressão trocando cada Column c por f(c.name)."""
    r = lambda x: subst(x, f)
    if isinstance(e, Column):
        return f(e.name)
    if isinstance(e, (Literal, Star)):
        return e
    if isinstance(e, BinOp):
        return BinOp(e.op, r(e.left), r(e.right))
    if isinstance(e, UnaryOp):
        return UnaryOp(e.op, r(e.operand))
    if isinstance(e, Func):
        return Func(e.name, [r(a) for a in e.args], e.distinct)
    if isinstance(e, InList):
        return InList(r(e.expr), [r(v) for v in e.values], e.negated)
    if isinstance(e, Between):
        return Between(r(e.expr), r(e.low), r(e.high), e.negated)
    if isinstance(e, IsNull):
        return IsNull(r(e.expr), e.negated)
    raise _NaoAplica


def _reescreve(cond, esq, mapa):
    """Reescreve as referências de cond (escopo esq) pelas expressões de mapa[i]."""
    def f(nome):
        m = casar(nome, esq)
        if len(m) != 1:
            raise _NaoAplica
        return copy.deepcopy(mapa[m[0]])
    return subst(cond, f)


def resolve_ok(e, esq) -> bool:
    return all(len(casar(r, esq)) == 1 for r in refs_rasas(e))


def pode_mover(c, de, para) -> bool:
    """c pode sair do escopo `de` e ir para `para` referenciando os mesmos atributos?"""
    if opaca(c):
        return False
    for r in refs_rasas(c):
        m1, m2 = casar(r, de), casar(r, para)
        if len(m1) != 1 or len(m2) != 1 or not compat(de[m1[0]], para[m2[0]]):
            return False
    return True


# ═══════════════════════════════════════════════════════════════════════
# 4. Validade de uma árvore (todas as referências resolvem sem ambiguidade)
# ═══════════════════════════════════════════════════════════════════════

class _Invalida(Exception):
    pass


def _checa(e, esq, onde):
    for r in refs_rasas(e):
        n = len(casar(r, esq))
        if n != 1:
            raise _Invalida(f"referência {r!r} {'ambígua' if n else 'inexistente'} em {onde} "
                            f"(atributos disponíveis: {', '.join(map(repr, esq))})")


def _valida(n, cat):
    esq = esquema(n, cat)
    if eh_folha(n):
        return
    for _, f in filhos(n):
        _valida(f, cat)
    if isinstance(n, Selection):
        _checa(n.condition, esquema(n.child, cat), "σ")
    elif isinstance(n, Projection):
        ce = esquema(n.child, cat)
        for it in n.items:
            if isinstance(it.expr, Star):
                if it.expr.table and not any(it.expr.table in a.quals for a in ce):
                    raise _Invalida(f"{it.expr.table}.* não existe")
            else:
                _checa(it.expr, ce, "π")
    elif isinstance(n, Grouping):
        ce = esquema(n.child, cat)
        for g in n.group_by:
            _checa(g, ce, "γ")
        for f, _ in n.aggregates:
            for a in f.args:
                if not isinstance(a, Star):
                    _checa(a, ce, "γ")
    elif isinstance(n, Sort):
        for k in n.keys:
            _checa(k.expr, esquema(n.child, cat), "τ")
    elif isinstance(n, Join):
        l, r = esquema(n.left, cat), esquema(n.right, cat)
        if n.condition is not None:
            _checa(n.condition, l + r, "⋈")
        for u in n.using or ():
            if len(casar(u, l)) != 1 or len(casar(u, r)) != 1:
                raise _Invalida(f"USING({u}) inválido")
    elif isinstance(n, SetOp):
        if len(esquema(n.left, cat)) != len(esquema(n.right, cat)):
            raise _Invalida("operandos de operação de conjunto com aridades diferentes")


def valido(n, cat) -> bool:
    try:
        _valida(n, cat)
        return True
    except (_Invalida, ErroOtimizador):
        return False


# ═══════════════════════════════════════════════════════════════════════
# 5. Modelo de custo (estimativas dos livros-texto)
# ═══════════════════════════════════════════════════════════════════════
#   |σ_{A=v}(r)| = n_r / V(A,r)      |σ_{A<v}(r)| ≈ n_r / 3
#   |r ⋈_{A=B} s| = n_r·n_s / max(V(A,r), V(B,s))
#   σ, π e ρ são feitos em pipeline (custo zero além do filho);
#   ⋈ com igualdade → hash join 2(b_r+b_s); sem igualdade e × → laço
#   aninhado por blocos b_r·b_s + b_r; todo resultado intermediário de
#   operador binário é materializado (b_saída). γ, δ, τ → ordenação externa.
#   b = n · nº_de_atributos · bytes_por_atributo / tamanho_do_bloco

@dataclass
class Est:
    n: float          # tuplas estimadas
    V: list           # valores distintos por atributo (alinhado ao esquema)
    custo: float      # custo acumulado em acessos a bloco


def blocos(n, ncols, cat):
    return max(1.0, n * max(ncols, 1) * cat.bpa / cat.bloco)


def _ordenacao(b):
    return 2.0 * b * max(1.0, math.log2(max(b, 2.0)))


def seletividade(e, esq, V) -> float:
    def v(x):
        if isinstance(x, Column):
            m = casar(x.name, esq)
            if len(m) == 1:
                return max(V[m[0]], 1.0)
        return None

    if isinstance(e, BinOp):
        if e.op == "AND":
            return seletividade(e.left, esq, V) * seletividade(e.right, esq, V)
        if e.op == "OR":
            a, b = seletividade(e.left, esq, V), seletividade(e.right, esq, V)
            return a + b - a * b
        if e.op in COMPARACOES:
            vl, vr = v(e.left), v(e.right)
            if e.op == "=":
                if vl and vr:
                    return 1.0 / max(vl, vr)
                return 1.0 / (vl or vr) if (vl or vr) else 0.5
            if e.op == "<>":
                vv = max(vl or 0, vr or 0)
                return 1.0 - 1.0 / vv if vv else 0.5
            return 1.0 / 3.0
        if e.op == "LIKE":
            return 0.1
        if e.op == "NOT LIKE":
            return 0.9
        return 0.5
    if isinstance(e, UnaryOp) and e.op == "NOT":
        return 1.0 - seletividade(e.operand, esq, V)
    if isinstance(e, InList):
        vv = v(e.expr)
        s = min(1.0, len(e.values) / vv) if vv else 0.5
        return 1.0 - s if e.negated else s
    if isinstance(e, Between):
        return 0.75 if e.negated else 0.25
    if isinstance(e, IsNull):
        return 0.95 if e.negated else 0.05
    if isinstance(e, Literal):
        return 0.0 if e.value == "FALSE" else 1.0
    return 0.5


def _tem_equijuncao(cond, l, r) -> bool:
    if cond is None:
        return False
    for c in conjuncoes(cond):
        if isinstance(c, BinOp) and c.op == "=" and isinstance(c.left, Column) and isinstance(c.right, Column):
            a, b = c.left.name, c.right.name
            if (len(casar(a, l)) == 1 and len(casar(b, r)) == 1) or \
               (len(casar(b, l)) == 1 and len(casar(a, r)) == 1):
                return True
    return False


def estimar(n, cat) -> Est:
    return _cache(n, "_est", cat, _estimar)


def _estimar(n, cat) -> Est:
    esq = esquema(n, cat)
    if isinstance(n, Relation):
        _, linhas, cols = cat.tabela(n.name)
        return Est(float(linhas), [float(cols[a.nome]) for a in esq], blocos(linhas, len(esq), cat))
    if isinstance(n, Rename):
        e = estimar(n.child, cat)
        return Est(e.n, e.V, e.custo)
    if isinstance(n, Selection):
        e, ce = estimar(n.child, cat), esquema(n.child, cat)
        nn = e.n * seletividade(n.condition, ce, e.V)
        V = [min(v, max(nn, 1.0)) for v in e.V]
        for c in conjuncoes(n.condition):
            if isinstance(c, BinOp) and c.op == "=":
                for col, lit in ((c.left, c.right), (c.right, c.left)):
                    if isinstance(col, Column) and isinstance(lit, Literal):
                        m = casar(col.name, ce)
                        if len(m) == 1:
                            V[m[0]] = 1.0
        return Est(nn, V, e.custo)
    if isinstance(n, Projection):
        e, ce = estimar(n.child, cat), esquema(n.child, cat)
        V = []
        for it in n.items:
            if isinstance(it.expr, Star):
                V += [e.V[i] for i, a in enumerate(ce) if it.expr.table is None or it.expr.table in a.quals]
            elif isinstance(it.expr, Column) and len(casar(it.expr.name, ce)) == 1:
                V.append(e.V[casar(it.expr.name, ce)[0]])
            else:
                V.append(max(e.n, 1.0))
        return Est(e.n, V, e.custo)
    if isinstance(n, Distinct):
        e = estimar(n.child, cat)
        nn = min(e.n, math.prod(e.V) if e.V else 1.0)
        return Est(nn, [min(v, max(nn, 1)) for v in e.V], e.custo + _ordenacao(blocos(e.n, len(esq), cat)))
    if isinstance(n, Sort):
        e = estimar(n.child, cat)
        return Est(e.n, e.V, e.custo + _ordenacao(blocos(e.n, len(esq), cat)))
    if isinstance(n, Grouping):
        e, ce = estimar(n.child, cat), esquema(n.child, cat)
        gv = []
        for g in n.group_by:
            m = casar(g.name, ce) if isinstance(g, Column) else []
            gv.append(e.V[m[0]] if len(m) == 1 else max(e.n, 1.0))
        nn = 1.0 if not n.group_by else max(1.0, min(e.n, math.prod(gv)))
        V = [min(v, nn) for v in gv] + [nn] * len(n.aggregates)
        return Est(nn, V, e.custo + _ordenacao(blocos(e.n, len(ce), cat)))
    if isinstance(n, (Product, Join)):
        el, er = estimar(n.left, cat), estimar(n.right, cat)
        l, r = esquema(n.left, cat), esquema(n.right, cat)
        comuns = _comuns(n, l, r) if isinstance(n, Join) else None
        if comuns is not None:
            s, V = 1.0, []
            for i, j in _plano_mescla(l, r, comuns):
                if i is not None and j is not None:
                    s /= max(el.V[i], er.V[j], 1.0)
                    V.append(min(el.V[i], er.V[j]))
                else:
                    V.append(el.V[i] if i is not None else er.V[j])
            equi = bool(comuns)
        else:
            cond = n.condition if isinstance(n, Join) else None
            V = el.V + er.V
            s = seletividade(cond, l + r, V) if cond is not None else 1.0
            equi = _tem_equijuncao(cond, l, r)
        interna = el.n * er.n * s
        tipo = n.kind if isinstance(n, Join) else "CROSS"
        nn = {"LEFT": max(interna, el.n), "RIGHT": max(interna, er.n),
              "FULL": max(interna, el.n, er.n)}.get(tipo, interna)
        V = [min(v, max(nn, 1.0)) for v in V]
        bl, br = blocos(el.n, len(l), cat), blocos(er.n, len(r), cat)
        alg = 2.0 * (bl + br) if equi else bl * br + bl
        return Est(nn, V, el.custo + er.custo + alg + blocos(nn, len(esq), cat))
    if isinstance(n, SetOp):
        el, er = estimar(n.left, cat), estimar(n.right, cat)
        nn = {"UNION": el.n + er.n, "INTERSECT": min(el.n, er.n)}.get(n.operation, el.n)
        V = [min(max(a, b), max(nn, 1.0)) for a, b in zip(el.V, er.V)]
        bl = blocos(el.n, len(esq), cat)
        br = blocos(er.n, len(esq), cat)
        return Est(nn, V, el.custo + er.custo + 2.0 * (bl + br) + blocos(nn, len(esq), cat))
    raise ErroOtimizador(f"Nó não suportado: {type(n).__name__}")


def custo(n, cat) -> float:
    return estimar(n, cat).custo


def tamanho(n) -> int:
    if eh_folha(n):
        return 1
    return 1 + sum(tamanho(f) for _, f in filhos(n))


# ═══════════════════════════════════════════════════════════════════════
# 6. Regras de equivalência (cada uma devolve reescritas locais do nó)
# ═══════════════════════════════════════════════════════════════════════
# Todas são geradores de (nome_da_regra, nova_subárvore). Uma reescrita só
# é aceita se a árvore inteira continuar válida (ver aplicar_passo).

def _tipo(n):
    return "CROSS" if isinstance(n, Product) else n.kind


def r_cascata_sigma(n, cat):
    """σθ1∧θ2(E) = σθ1(σθ2(E))  e  σθ1(σθ2(E)) = σθ2(σθ1(E))"""
    if not isinstance(n, Selection):
        return
    cs = conjuncoes(n.condition)
    if len(cs) > 1:
        for i, c in enumerate(cs):
            yield "σ: desmembrar seleção conjuntiva", Selection(c, Selection(e_logico(cs[:i] + cs[i + 1:]), n.child))
    if isinstance(n.child, Selection):
        yield "σ: juntar seleções em cascata", Selection(BinOp("AND", n.condition, n.child.condition), n.child.child)
        yield "σ: comutatividade da seleção", Selection(n.child.condition, Selection(n.condition, n.child.child))


def r_desce_sigma(n, cat):
    """Push-down da seleção e σθ(E1×E2) = E1⋈θE2 / σθ1(E1⋈θ2E2) = E1⋈θ1∧θ2E2."""
    if not isinstance(n, Selection):
        return
    cond, f = n.condition, n.child
    esq_n = esquema(n, cat)

    if isinstance(f, (Product, Join)):
        l, r = esquema(f.left, cat), esquema(f.right, cat)
        t = _tipo(f)
        if t in ("CROSS", "INNER", "NATURAL", "LEFT") and pode_mover(cond, esq_n, l):
            yield "σ: push-down através da junção (lado esquerdo)", novo_no(f, left=Selection(cond, f.left))
        if t in ("CROSS", "INNER", "NATURAL", "RIGHT") and pode_mover(cond, esq_n, r):
            yield "σ: push-down através da junção (lado direito)", novo_no(f, right=Selection(cond, f.right))
        if isinstance(f, Product) and not opaca(cond):
            yield "σθ(E1 × E2) = E1 ⋈θ E2", Join("INNER", cond, None, f.left, f.right)
        if isinstance(f, Join) and f.kind == "INNER" and f.condition is not None:
            yield "σθ1(E1 ⋈θ2 E2) = E1 ⋈θ1∧θ2 E2", novo_no(f, condition=BinOp("AND", f.condition, cond))

    elif isinstance(f, Projection) and not opaca(cond):
        ce = esquema(f.child, cat)
        mapa = []
        for it in f.items:
            if isinstance(it.expr, Star):
                mapa += [Column(_ref(i, ce)) for i, a in enumerate(ce)
                         if it.expr.table is None or it.expr.table in a.quals]
            else:
                mapa.append(it.expr)
        nova = _reescreve(cond, esq_n, mapa)
        if not tem_agregacao(nova) and not opaca(nova):
            yield "σ: push-down através da projeção", novo_no(f, child=Selection(nova, f.child))

    elif isinstance(f, Rename) and not eh_folha(f) and not opaca(cond):
        ce = esquema(f.child, cat)
        nova = _reescreve(cond, esq_n, [Column(_ref(i, ce)) for i in range(len(ce))])
        yield "σ: push-down para dentro da subconsulta (através de ρ)", novo_no(f, child=Selection(nova, f.child))

    elif isinstance(f, Grouping) and not opaca(cond):
        ng = len(f.group_by)

        def g(nome):
            m = casar(nome, esq_n)
            if len(m) != 1 or m[0] >= ng:
                raise _NaoAplica
            return copy.deepcopy(f.group_by[m[0]])
        yield "σ: condição do HAVING sobre atributos de agrupamento desce antes de γ", \
            novo_no(f, child=Selection(subst(cond, g), f.child))

    elif isinstance(f, (Distinct, Sort)):
        yield "σ comuta com δ/τ", novo_no(f, child=Selection(cond, f.child))

    elif isinstance(f, SetOp) and not opaca(cond):
        l, r = esquema(f.left, cat), esquema(f.right, cat)
        if len(l) == len(r):
            cl = _reescreve(cond, esq_n, [Column(_ref(i, l)) for i in range(len(l))])
            cr = _reescreve(cond, esq_n, [Column(_ref(i, r)) for i in range(len(r))])
            sym = S.SYM["unicode"][f.operation]
            yield f"σ distribui sobre {sym}", novo_no(f, left=Selection(cl, f.left), right=Selection(cr, f.right))
            if f.operation in ("INTERSECT", "EXCEPT"):
                yield f"σθ(E1 {sym} E2) = σθ(E1) {sym} E2", novo_no(f, left=Selection(cl, f.left))


def r_sobe_sigma(n, cat):
    """Inverso do push-down: σθ(E1) ⋈ E2 → σθ(E1 ⋈ E2)."""
    if not isinstance(n, (Product, Join)):
        return
    t, esq_n = _tipo(n), esquema(n, cat)
    if isinstance(n.left, Selection) and t in ("CROSS", "INNER", "NATURAL", "LEFT") and \
            pode_mover(n.left.condition, esquema(n.left, cat), esq_n):
        yield "σ: subir seleção acima da junção (inverso)", Selection(n.left.condition, novo_no(n, left=n.left.child))
    if isinstance(n.right, Selection) and t in ("CROSS", "INNER", "NATURAL", "RIGHT") and \
            pode_mover(n.right.condition, esquema(n.right, cat), esq_n):
        yield "σ: subir seleção acima da junção (inverso)", Selection(n.right.condition, novo_no(n, right=n.right.child))


def r_desfaz_juncao(n, cat):
    """Inverso: E1 ⋈θ1∧θ2 E2 → σθ1(E1 ⋈θ2 E2) e E1 ⋈θ E2 → σθ(E1 × E2)."""
    if isinstance(n, Join) and n.kind == "INNER" and n.condition is not None:
        cs = conjuncoes(n.condition)
        for i, c in enumerate(cs):
            resto = cs[:i] + cs[i + 1:]
            base_ = novo_no(n, condition=e_logico(resto)) if resto else Product(n.left, n.right)
            yield "E1 ⋈θ E2 = σθ(E1 × E2) (inverso)", Selection(c, base_)


def r_comutatividade(n, cat):
    if isinstance(n, Product):
        yield "comutatividade de ×", Product(n.right, n.left)
    elif isinstance(n, Join):
        if n.kind in ("INNER", "NATURAL", "FULL"):
            yield "comutatividade de ⋈", novo_no(n, left=n.right, right=n.left)
        elif n.kind in ("LEFT", "RIGHT"):
            yield "E1 ⟕ E2 = E2 ⟖ E1", novo_no(n, kind="RIGHT" if n.kind == "LEFT" else "LEFT",
                                              left=n.right, right=n.left)
    elif isinstance(n, SetOp) and n.operation in ("UNION", "INTERSECT"):
        l, r = esquema(n.left, cat), esquema(n.right, cat)
        if [a.nome for a in l] == [a.nome for a in r]:
            yield f"comutatividade de {S.SYM['unicode'][n.operation]}", novo_no(n, left=n.right, right=n.left)


def _eh_theta(x):
    return isinstance(x, Product) or (isinstance(x, Join) and x.kind == "INNER"
                                      and x.using is None and x.condition is not None)


def _conds(x):
    return [] if isinstance(x, Product) else conjuncoes(x.condition)


def _monta(cs, l, r):
    return Join("INNER", e_logico(cs), None, l, r) if cs else Product(l, r)


def r_associatividade(n, cat):
    """(E1 ⋈θ1 E2) ⋈θ2∧θ3 E3 = E1 ⋈θ1∧θ3 (E2 ⋈θ2 E3), θ2 só com atributos de E2 e E3."""
    if _eh_theta(n):
        esq_n = esquema(n, cat)
        if _eh_theta(n.left):
            A, B, C = n.left.left, n.left.right, n.right
            cs = _conds(n.left) + _conds(n)
            interno = esquema(B, cat) + esquema(C, cat)
            dentro = [pode_mover(c, esq_n, interno) for c in cs]
            yield "associatividade da junção θ", _monta([c for c, d in zip(cs, dentro) if not d], A,
                                                         _monta([c for c, d in zip(cs, dentro) if d], B, C))
        if _eh_theta(n.right):
            A, B, C = n.left, n.right.left, n.right.right
            cs = _conds(n.right) + _conds(n)
            interno = esquema(A, cat) + esquema(B, cat)
            dentro = [pode_mover(c, esq_n, interno) for c in cs]
            yield "associatividade da junção θ", _monta([c for c, d in zip(cs, dentro) if not d],
                                                         _monta([c for c, d in zip(cs, dentro) if d], A, B), C)
    nat = lambda x: isinstance(x, Join) and x.kind == "NATURAL"
    if nat(n) and nat(n.left):
        yield "associatividade da junção natural", Join("NATURAL", None, None, n.left.left,
                                                        Join("NATURAL", None, None, n.left.right, n.right))
    if nat(n) and nat(n.right):
        yield "associatividade da junção natural", Join("NATURAL", None, None,
                                                        Join("NATURAL", None, None, n.left, n.right.left),
                                                        n.right.right)


def r_associatividade_conjuntos(n, cat):
    if isinstance(n, SetOp) and n.operation in ("UNION", "INTERSECT"):
        sym = S.SYM["unicode"][n.operation]
        mesmo = lambda x: isinstance(x, SetOp) and x.operation == n.operation and x.all == n.all
        if mesmo(n.left):
            yield f"associatividade de {sym}", SetOp(n.operation, n.all, n.left.left,
                                                     SetOp(n.operation, n.all, n.left.right, n.right))
        if mesmo(n.right):
            yield f"associatividade de {sym}", SetOp(n.operation, n.all,
                                                     SetOp(n.operation, n.all, n.left, n.right.left), n.right.right)


def _necessarios(exprs, esq, estrelas=(), nomes_extra=()):
    """Índices de esq usados por exprs (inclui refs dentro de subconsultas)."""
    idx = set()
    for e in exprs:
        for nome in refs_profundas(e):
            idx |= set(casar(nome, esq))
    for st in estrelas:
        idx |= {i for i, a in enumerate(esq) if st.table is None or st.table in a.quals}
    idx |= {i for i, a in enumerate(esq) if a.nome in nomes_extra}
    return sorted(idx)


def _projecao(idx, esq, filho):
    return Projection([SelectItem(Column(_ref(i, esq))) for i in idx], filho)


def r_desce_pi(n, cat):
    """Push-down/cascata de projeções:
         πL1∪L2(E1 ⋈θ E2) = πL1∪L2(πL1∪L3(E1) ⋈θ πL2∪L4(E2))
         πL(σθ(E)) = πL(σθ(πL∪attr(θ)(E)))
         πL1(πL2(E)) = πL1(E)"""
    if not isinstance(n, Projection):
        return
    f = n.child
    exprs = [it.expr for it in n.items if not isinstance(it.expr, Star)]
    estrelas = [it.expr for it in n.items if isinstance(it.expr, Star)]

    if isinstance(f, Selection):
        ce = esquema(f.child, cat)
        idx = _necessarios(exprs + [f.condition], ce, estrelas)
        if idx and len(idx) < len(ce):
            yield "π: push-down através da seleção", \
                novo_no(n, child=novo_no(f, child=_projecao(idx, ce, f.child)))

    elif isinstance(f, (Product, Join)):
        l, r = esquema(f.left, cat), esquema(f.right, cat)
        extra, comuns = list(exprs), []
        if isinstance(f, Join):
            if f.condition is not None:
                extra.append(f.condition)
            comuns = _comuns(f, l, r) or []
        il = _necessarios(extra, l, estrelas, comuns)
        ir = _necessarios(extra, r, estrelas, comuns)
        nl = _projecao(il, l, f.left) if il and len(il) < len(l) else f.left
        nr = _projecao(ir, r, f.right) if ir and len(ir) < len(r) else f.right
        if nl is not f.left or nr is not f.right:
            yield "π: push-down através da junção", novo_no(n, child=novo_no(f, left=nl, right=nr))

    elif isinstance(f, Projection) and not estrelas:
        simples = all(isinstance(it.expr, Column) and (it.alias is None or it.alias == it.expr.name)
                      for it in f.items)
        if simples:
            cf, ce = esquema(f, cat), esquema(f.child, cat)
            if all(pode_mover(e, cf, ce) for e in exprs):
                yield "π: cascata de projeções (só a última é necessária)", novo_no(n, child=f.child)


def r_pi_antes_de_gamma(n, cat):
    """Projeta só o que γ usa (atributos de agrupamento e argumentos das agregações)."""
    if isinstance(n, Grouping):
        ce = esquema(n.child, cat)
        exprs = list(n.group_by) + [a for f, _ in n.aggregates for a in f.args if not isinstance(a, Star)]
        idx = _necessarios(exprs, ce)
        if idx and len(idx) < len(ce):
            yield "π: projetar só o necessário antes de γ", novo_no(n, child=_projecao(idx, ce, n.child))


REGRAS = [r_cascata_sigma, r_desce_sigma, r_sobe_sigma, r_desfaz_juncao, r_comutatividade,
          r_associatividade, r_associatividade_conjuntos, r_desce_pi, r_pi_antes_de_gamma]


# ═══════════════════════════════════════════════════════════════════════
# 7. Aplicação de regras sobre a árvore inteira
# ═══════════════════════════════════════════════════════════════════════

def nos(raiz, caminho=()):
    """(caminho, nó) para todos os nós internos e folhas (sem entrar nas folhas)."""
    yield caminho, raiz
    for attr, f in filhos(raiz):
        yield from nos(f, caminho + (attr,))


def substituir(no, caminho, novo):
    if not caminho:
        return novo
    attr = caminho[0]
    return novo_no(no, **{attr: substituir(getattr(no, attr), caminho[1:], novo)})


def _elimina_pi_ok(raiz, caminho):
    """Inverso do push-down de π: uma projeção intermediária pode sumir se,
    subindo até a próxima π/γ (que volta a restringir os atributos), só
    houver σ, × e junções θ. Junções natural/USING, δ, ρ e operações de
    conjunto mudam de significado com atributos a mais, então bloqueiam."""
    anc, no = [], raiz
    for attr in caminho:
        anc.append(no)
        no = getattr(no, attr)
    for a in reversed(anc):
        if isinstance(a, Projection):
            return not any(isinstance(it.expr, Star) for it in a.items)
        if isinstance(a, Grouping):
            return True
        if isinstance(a, (Selection, Product)):
            continue
        if isinstance(a, Join) and a.kind != "NATURAL" and not a.using:
            continue
        return False
    return False


def candidatos(raiz, cat):
    out = []
    for caminho, no in nos(raiz):
        for regra in REGRAS:
            try:
                for nome, novo in regra(no, cat):
                    out.append((nome, caminho, novo))
            except _NaoAplica:
                pass
        if caminho and isinstance(no, Projection) and all(
                isinstance(it.expr, Column) and (it.alias is None or it.alias == it.expr.name)
                for it in no.items) and _elimina_pi_ok(raiz, caminho):
            out.append(("π: eliminar projeção intermediária (inverso do push-down)", caminho, no.child))
    return out


def aplicar_passo(raiz, cat, rng=random):
    """Aplica UMA regra de equivalência aleatória. Sorteia primeiro a regra
    (para as regras raras não serem abafadas pelas comuns) e depois o local."""
    por_regra = {}
    for nome, caminho, novo in candidatos(raiz, cat):
        por_regra.setdefault(nome, []).append((caminho, novo))
    nomes = list(por_regra)
    rng.shuffle(nomes)
    for nome in nomes:
        opcoes = por_regra[nome]
        rng.shuffle(opcoes)
        for caminho, novo in opcoes:
            nova = substituir(raiz, caminho, novo)
            if valido(nova, cat):
                return nome, nova
    return None


# ═══════════════════════════════════════════════════════════════════════
# 8. Cruzamento: troca de subárvores equivalentes
# ═══════════════════════════════════════════════════════════════════════
# Assinatura de uma subárvore σ-π-⋈θ-×: (folhas, predicados aplicados,
# atributos de saída). Duas subárvores com a mesma assinatura calculam
# πsaída(σ∧predicados(×folhas)) — logo são equivalentes (multiconjunto).

def _marca_folhas(raiz):
    for k, (_, no) in enumerate(c for c in nos(raiz) if eh_folha(c[1])):
        no._uid = k


def _canon(c, esq):
    def f(nome):
        m = casar(nome, esq)
        if len(m) != 1:
            raise _NaoAplica
        a = esq[m[0]]
        return Column(a.nome + "@" + ",".join(sorted(a.quals)))
    e = subst(c, f)
    if isinstance(e, BinOp) and e.op == "=":
        return " = ".join(sorted([fmt(e.left), fmt(e.right)]))
    return fmt(e)


def assinatura(n, cat):
    return _cache(n, "_sig", cat, _assinatura)


def _assinatura(n, cat):
    if eh_folha(n):
        return (frozenset({n.__dict__.get("_uid", id(n))}), frozenset(), frozenset(esquema(n, cat)))
    try:
        if isinstance(n, Selection) and not opaca(n.condition):
            s = assinatura(n.child, cat)
            if s is None:
                return None
            ce = esquema(n.child, cat)
            return (s[0], s[1] | {_canon(c, ce) for c in conjuncoes(n.condition)}, s[2])
        if isinstance(n, Projection) and all(
                isinstance(it.expr, Column) and (it.alias is None or it.alias == it.expr.name) for it in n.items):
            s = assinatura(n.child, cat)
            return None if s is None else (s[0], s[1], frozenset(esquema(n, cat)))
        if _eh_theta(n):
            sl, sr = assinatura(n.left, cat), assinatura(n.right, cat)
            if sl is None or sr is None:
                return None
            preds = sl[1] | sr[1]
            if isinstance(n, Join):
                if opaca(n.condition):
                    return None
                preds |= {_canon(c, esquema(n, cat)) for c in conjuncoes(n.condition)}
            return (sl[0] | sr[0], preds, sl[2] | sr[2])
    except _NaoAplica:
        return None
    return None


def cruzar_raizes(ra, rb, cat, rng=random):
    """Devolve (nova_a, nova_b) trocando subárvores equivalentes, ou None."""
    indice = {}
    for cam, no in nos(ra):
        if cam and not eh_folha(no):
            s = assinatura(no, cat)
            if s is not None:
                indice.setdefault(s, []).append((cam, no))
    pares = []
    for cam, no in nos(rb):
        if cam and not eh_folha(no):
            s = assinatura(no, cat)
            for cam_a, no_a in indice.get(s, ()) if s is not None else ():
                if no_a.render() != no.render():
                    pares.append((cam_a, no_a, cam, no))
    rng.shuffle(pares)
    for cam_a, no_a, cam_b, no_b in pares:
        na, nb = substituir(ra, cam_a, no_b), substituir(rb, cam_b, no_a)
        if valido(na, cat) and valido(nb, cat):
            return na, nb
    return None


# ═══════════════════════════════════════════════════════════════════════
# 9. Verificação: executa as expressões em bancos de dados aleatórios
# ═══════════════════════════════════════════════════════════════════════

def _valor_literal(txt):
    if txt == "NULL":
        return None
    if txt in ("TRUE", "FALSE"):
        return txt == "TRUE"
    if txt.startswith("'"):
        return txt[1:-1].replace("''", "'")
    return float(txt) if "." in txt else int(txt)


def _k(v):
    return (isinstance(v, str), v)


def _cmp(op, a, b):
    if a is None or b is None:
        return None
    ka, kb = _k(a), _k(b)
    return {"=": ka == kb, "<>": ka != kb, "<": ka < kb, ">": ka > kb, "<=": ka <= kb, ">=": ka >= kb}[op]


def _e3(a, b):
    if a is False or b is False:
        return False
    return None if a is None or b is None else True


def _ou3(a, b):
    if a is True or b is True:
        return True
    return None if a is None or b is None else False


def _nao3(a):
    return None if a is None else not a


class _Ctx:
    __slots__ = ("esq", "linha", "fora")

    def __init__(self, esq, linha, fora):
        self.esq, self.linha, self.fora = esq, linha, fora

    def busca(self, nome):
        c = self
        while c is not None:
            m = casar(nome, c.esq)
            if m:
                return c.linha[m[0]]
            c = c.fora
        raise ErroOtimizador(f"atributo {nome!r} não encontrado ao executar a expressão")


_SUBCONSULTAS = {}


def _sub_ra(q):
    k = id(q)
    if k not in _SUBCONSULTAS:
        _SUBCONSULTAS[k] = (q, to_ra(q))
    return _SUBCONSULTAS[k][1]


def _in3(x, vals, neg):
    if x is None:
        return None
    if any(_cmp("=", x, v) for v in vals if v is not None):
        r = True
    elif any(v is None for v in vals):
        r = None
    else:
        r = False
    return _nao3(r) if neg else r


def _ev(e, ctx, db, cat):
    ev = lambda x: _ev(x, ctx, db, cat)
    if isinstance(e, Column):
        return ctx.busca(e.name)
    if isinstance(e, Literal):
        return _valor_literal(e.value)
    if isinstance(e, BinOp):
        if e.op == "AND":
            a = ev(e.left)
            return False if a is False else _e3(a, ev(e.right))
        if e.op == "OR":
            a = ev(e.left)
            return True if a is True else _ou3(a, ev(e.right))
        a, b = ev(e.left), ev(e.right)
        if e.op in COMPARACOES:
            return _cmp(e.op, a, b)
        if e.op in ("LIKE", "NOT LIKE"):
            if a is None or b is None:
                return None
            padrao = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in str(b))
            r = re.fullmatch(padrao, str(a), re.S) is not None
            return r if e.op == "LIKE" else not r
        if a is None or b is None:
            return None
        try:
            return {"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b,
                    "/": lambda: a / b, "||": lambda: f"{a}{b}"}[e.op]()
        except (TypeError, ZeroDivisionError):
            return None
    if isinstance(e, UnaryOp):
        v = ev(e.operand)
        if e.op == "NOT":
            return _nao3(v)
        try:
            return None if v is None else -v
        except TypeError:
            return None
    if isinstance(e, InList):
        return _in3(ev(e.expr), [ev(v) for v in e.values], e.negated)
    if isinstance(e, InSubquery):
        _, linhas = avaliar_ra(_sub_ra(e.query), db, cat, ctx)
        return _in3(ev(e.expr), [r[0] for r in linhas], e.negated)
    if isinstance(e, Exists):
        _, linhas = avaliar_ra(_sub_ra(e.query), db, cat, ctx)
        return bool(linhas) != e.negated
    if isinstance(e, SubqueryExpr):
        _, linhas = avaliar_ra(_sub_ra(e.query), db, cat, ctx)
        return linhas[0][0] if linhas else None
    if isinstance(e, Between):
        x = ev(e.expr)
        r = _e3(_cmp(">=", x, ev(e.low)), _cmp("<=", x, ev(e.high)))
        return _nao3(r) if e.negated else r
    if isinstance(e, IsNull):
        return (ev(e.expr) is None) != e.negated
    if isinstance(e, Func):
        args = [ev(a) for a in e.args]
        fs = {"UPPER": lambda v: v.upper() if isinstance(v, str) else v,
              "LOWER": lambda v: v.lower() if isinstance(v, str) else v,
              "ABS": lambda v: abs(v) if isinstance(v, (int, float)) else v,
              "LENGTH": lambda v: len(str(v)) if v is not None else None}
        if e.name == "COALESCE":
            return next((a for a in args if a is not None), None)
        if e.name in fs and len(args) == 1:
            return fs[e.name](args[0])
        raise ErroOtimizador(f"função {e.name} não suportada na verificação")
    raise ErroOtimizador(f"expressão não suportada na verificação: {e!r}")


def _dedup(linhas):
    return list(dict.fromkeys(linhas))


def _agregado(f, linhas, ce, db, cat, fora):
    if f.args and isinstance(f.args[0], Star):
        vals = [1] * len(linhas)
    else:
        vals = [v for v in (_ev(f.args[0], _Ctx(ce, r, fora), db, cat) for r in linhas) if v is not None]
    if f.distinct:
        vals = _dedup(vals)
    if f.name == "COUNT":
        return len(vals)
    if not vals:
        return None
    try:
        if f.name == "SUM":
            return sum(vals)
        if f.name == "AVG":
            return sum(vals) / len(vals)
    except TypeError:
        return None
    return (min if f.name == "MIN" else max)(vals, key=_k)


def avaliar_ra(n, db, cat, fora=None):
    """Executa a árvore de AR sobre db (semântica de multiconjunto). → (esquema, linhas)"""
    esq = esquema(n, cat)
    if isinstance(n, Relation):
        _, _, cols = cat.tabela(n.name)
        return esq, [tuple(row[c] for c in cols) for row in db[cat.chave(n.name)]]
    if isinstance(n, (Rename, Sort)):
        return esq, avaliar_ra(n.child, db, cat, fora)[1]
    if isinstance(n, Distinct):
        return esq, _dedup(avaliar_ra(n.child, db, cat, fora)[1])
    if isinstance(n, Selection):
        ce, ls = avaliar_ra(n.child, db, cat, fora)
        return esq, [r for r in ls if _ev(n.condition, _Ctx(ce, r, fora), db, cat) is True]
    if isinstance(n, Projection):
        ce, ls = avaliar_ra(n.child, db, cat, fora)
        out = []
        for r in ls:
            linha = []
            for it in n.items:
                if isinstance(it.expr, Star):
                    linha += [r[i] for i, a in enumerate(ce) if it.expr.table is None or it.expr.table in a.quals]
                else:
                    linha.append(_ev(it.expr, _Ctx(ce, r, fora), db, cat))
            out.append(tuple(linha))
        return esq, out
    if isinstance(n, Grouping):
        ce, ls = avaliar_ra(n.child, db, cat, fora)
        grupos = {}
        for r in ls:
            chave = tuple(_ev(g, _Ctx(ce, r, fora), db, cat) for g in n.group_by)
            grupos.setdefault(chave, []).append(r)
        if not n.group_by and not grupos:
            grupos[()] = []
        return esq, [chave + tuple(_agregado(f, rs, ce, db, cat, fora) for f, _ in n.aggregates)
                     for chave, rs in grupos.items()]
    if isinstance(n, Product):
        _, L = avaliar_ra(n.left, db, cat, fora)
        _, R = avaliar_ra(n.right, db, cat, fora)
        return esq, [a + b for a in L for b in R]
    if isinstance(n, Join):
        l, L = avaliar_ra(n.left, db, cat, fora)
        r, R = avaliar_ra(n.right, db, cat, fora)
        comuns = _comuns(n, l, r)
        if comuns is None:
            lr = l + r

            def casa(a, b):
                return _ev(n.condition, _Ctx(lr, a + b, fora), db, cat) is True

            def junta(a, b):
                return (a or (None,) * len(l)) + (b or (None,) * len(r))
        else:
            plano = _plano_mescla(l, r, comuns)
            pares = [(i, j) for i, j in plano if i is not None and j is not None]

            def casa(a, b):
                return all(_cmp("=", a[i], b[j]) is True for i, j in pares)

            def junta(a, b):
                out = []
                for i, j in plano:
                    va = a[i] if (a is not None and i is not None) else None
                    vb = b[j] if (b is not None and j is not None) else None
                    if i is not None and j is not None:
                        out.append(vb if n.kind == "RIGHT" else (va if va is not None else vb))
                    else:
                        out.append(va if i is not None else vb)
                return tuple(out)
        out, usados = [], set()
        for a in L:
            achou = False
            for jb, b in enumerate(R):
                if casa(a, b):
                    out.append(junta(a, b))
                    achou = True
                    usados.add(jb)
            if not achou and n.kind in ("LEFT", "FULL"):
                out.append(junta(a, None))
        if n.kind in ("RIGHT", "FULL"):
            out += [junta(None, b) for jb, b in enumerate(R) if jb not in usados]
        return esq, out
    if isinstance(n, SetOp):
        _, L = avaliar_ra(n.left, db, cat, fora)
        _, R = avaliar_ra(n.right, db, cat, fora)
        if n.operation == "UNION":
            return esq, (L + R) if n.all else _dedup(L + R)
        cR, res = Counter(R), []
        if n.operation == "INTERSECT":
            if n.all:
                for x in L:
                    if cR[x] > 0:
                        res.append(x)
                        cR[x] -= 1
                return esq, res
            return esq, _dedup([x for x in L if x in cR])
        if n.all:
            for x in L:
                if cR[x] > 0:
                    cR[x] -= 1
                else:
                    res.append(x)
            return esq, res
        return esq, _dedup([x for x in L if x not in cR])
    raise ErroOtimizador(f"Nó não suportado na verificação: {type(n).__name__}")


def _normaliza(esq, linhas):
    # ordem das colunas e das tuplas é irrelevante (slides: equivalência por conjunto de atributos)
    return Counter(tuple(sorted((a.nome, repr(v)) for a, v in zip(esq, r))) for r in linhas)


def _literais_da_arvore(raiz):
    vals = set()
    for _, no in nos(raiz):
        for x in _percorre([getattr(no, k, None) for k in ("condition", "items", "group_by", "aggregates", "keys")]):
            if isinstance(x, Literal) and x.value not in ("NULL", "TRUE", "FALSE"):
                v = _valor_literal(x.value)
                vals.add(v)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    vals |= {v - 1, v + 1}
    return sorted(vals, key=_k)


# ── Perfil da consulta: o que o gerador precisa saber para "mirar" ────────
# O gerador antigo sorteava cada coluna de forma independente num domínio
# único ([0, 1, 2] + literais). Em consultas com várias junções e filtros,
# quase todo banco dava resultado vazio nas duas expressões, e "vazio =
# vazio" passava sem testar nada. O perfil diz, para cada (tabela, coluna):
#   • se ela é CHAVE DE JUNÇÃO (comparada com outra coluna, ⋈ natural/USING,
#     IN (SELECT ...), mesma posição em ∪/∩/−): todas as colunas ligadas
#     entre si formam um grupo e recebem valores de um domínio pequeno
#     (CHAVES), para casarem com frequência;
#   • quais LITERAIS ela é comparada (=, <, >, LIKE, IN, BETWEEN), com os
#     vizinhos ±1 dos números, para os filtros passarem em parte das linhas
#     e as fronteiras (> × ≥) continuarem sendo testadas;
#   • um valor ALVO que satisfaz os filtros da coluna (ex.: > 30 → 31).
# Mesmo assim, sortear valores independentes raramente faz TODAS as junções
# e filtros casarem na mesma combinação de linhas (≈ 4% numa consulta de 4
# tabelas). Por isso o gerador pode PLANTAR uma linha testemunha em cada
# tabela da consulta: as colunas de junção recebem a mesma chave em todo o
# grupo e as colunas com filtro recebem o valor alvo. As outras linhas
# continuam aleatórias — umas passam, outras não —, que é o que expõe uma
# regra errada.

CHAVES = (1, 2, 3)          # domínio das chaves de junção
P_NULL = 0.08               # proporção de NULLs em qualquer coluna
P_CHAVE = 0.75              # chave de junção: P(valor de CHAVES)
P_LITERAL = 0.5             # coluna com filtro: P(literal do filtro)
P_TABELA_VAZIA = 0.1        # tabela usada na consulta: P(ficar sem linhas)
_INVERSO = {"<": ">", ">": "<", "<=": ">=", ">=": "<="}


def _numero(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _casa_like(texto, padrao):
    rx = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in str(padrao))
    return re.fullmatch(rx, str(texto), re.S) is not None


def _satisfaz(op, v):
    """Valores x tais que `x op v` é verdadeiro (candidatos para a testemunha)."""
    if op in ("=", ">=", "<="):
        return [v]
    if op == ">":
        return [v + 1] if _numero(v) else [v + "~"] if isinstance(v, str) else []
    if op == "<":
        return [v - 1] if _numero(v) else [""] if isinstance(v, str) and v else []
    if op == "<>":
        return [v + 1] if _numero(v) else [v + "x"] if isinstance(v, str) else [not v]
    if op == "LIKE":
        return [str(v).replace("%", "").replace("_", "x")]
    if op == "IN":
        return list(v[:1])
    return []


def _passa(op, v, x):
    if op == "LIKE":
        return x is not None and _casa_like(x, v)
    if op == "IN":
        return any(_cmp("=", x, y) for y in v)
    return _cmp(op, x, v) is True


class Perfil:
    """Como gerar os valores de cada (tabela, coluna) para uma consulta."""

    def __init__(self):
        self.tabelas = set()      # tabelas (chaves do catálogo) usadas pela consulta
        self.grupo = {}           # (tabela, coluna) → representante do grupo de junção
        self.lits = {}            # (tabela, coluna) → literais comparados com a coluna
        self.lits_grupo = {}      # representante do grupo → literais de todo o grupo
        self.alvo = {}            # (tabela, coluna) → valor que satisfaz os filtros da coluna

    def __repr__(self):
        grupos = {}
        for x, g in self.grupo.items():
            grupos.setdefault(g, []).append(f"{x[0]}.{x[1]}")
        return (f"Perfil(tabelas={sorted(self.tabelas)}, "
                f"junções={[sorted(v) for v in grupos.values()]}, "
                f"filtros={ {f'{t}.{c}': v for (t, c), v in sorted(self.lits.items())} })")


def perfil_consulta(raiz, cat) -> Perfil:
    """Perfil da consulta `raiz` (guardado no próprio nó, como esquema/estimar)."""
    return _cache(raiz, "_perfil", cat, _perfil_consulta)


def _perfil_consulta(raiz, cat):
    p = Perfil()
    apelidos = {}                                  # alias ou nome → chaves do catálogo

    def registra(nome, alias=None):
        try:
            k = cat.chave(nome)
        except ErroOtimizador:
            return
        p.tabelas.add(k)
        for a in {nome, nome.split(".")[-1], alias} - {None}:
            apelidos.setdefault(a, set()).add(k)

    def tabelas_sob(n):
        out = set()
        for _, x in nos(n):
            rel = x.child if isinstance(x, Rename) and eh_folha(x) else x
            if isinstance(rel, Relation):
                try:
                    out.add(cat.chave(rel.name))
                except ErroOtimizador:
                    pass
        return out

    # 1) tabelas e apelidos (da árvore e das subconsultas dentro das condições)
    exprs = []
    for _, no in nos(raiz):
        if isinstance(no, Relation):
            registra(no.name)
        elif isinstance(no, Rename) and eh_folha(no):
            registra(no.child.name, no.name)
        for campo in ("condition", "items", "group_by", "aggregates", "keys"):
            v = getattr(no, campo, None)
            if v is not None:
                exprs.append(v)
    for x in _percorre(exprs):
        if isinstance(x, S.TableName):
            registra(x.name, x.alias)

    def cols(k):
        return cat.tabelas[k][2]

    def resolve(ref):
        """(tabela, coluna) a que a referência pode se referir. Apelidos de
        subconsultas no FROM (não são tabelas) caem na busca só pelo nome."""
        if "." in ref:
            q, c = ref.rsplit(".", 1)
            ks = apelidos.get(q) or p.tabelas
        else:
            c, ks = ref, p.tabelas
        return [(k, c) for k in sorted(ks) if c in cols(k)]

    # 2) grupos de junção (union-find)
    pai = {}

    def acha(x):
        pai.setdefault(x, x)
        while pai[x] != x:
            pai[x] = pai[pai[x]]
            x = pai[x]
        return x

    def une(a, b):
        if a and b:
            r = acha(a[0])
            for x in a[1:] + b:
                pai[acha(x)] = r

    def valores(lit):
        v = _valor_literal(lit.value)
        if v is None:
            return []
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return [v, v - 1, v + 1]
        return [v]

    restricoes = {}                                # (tabela, coluna) → [(op, valor), ...]

    def literal(col, lits, op=None):
        refs = resolve(col.name)
        lits = [lit for lit in lits if isinstance(lit, Literal)]
        for lit in lits:
            for v in valores(lit):
                if op == "LIKE" and isinstance(v, str):
                    v = v.replace("%", "").replace("_", "x")       # um texto que casa com o padrão
                for x in refs:
                    p.lits.setdefault(x, set()).add(v)
        prims = [_valor_literal(lit.value) for lit in lits]
        if op == "IN":
            restr = [("IN", tuple(v for v in prims if v is not None))]
        elif op in COMPARACOES or op == "LIKE":
            restr = [(op, v) for v in prims if v is not None]
        else:
            restr = []
        for x in refs:
            restricoes.setdefault(x, []).extend(restr)

    for x in _percorre(exprs):
        if isinstance(x, BinOp) and (x.op in COMPARACOES or x.op in ("LIKE", "NOT LIKE")):
            l, r = x.left, x.right
            if isinstance(l, Column) and isinstance(r, Column):
                une(resolve(l.name), resolve(r.name))
            elif isinstance(l, Column):
                literal(l, [r], x.op)
            elif isinstance(r, Column):
                literal(r, [l], _INVERSO.get(x.op, x.op))
        elif isinstance(x, InList) and isinstance(x.expr, Column):
            literal(x.expr, x.values, None if x.negated else "IN")
        elif isinstance(x, Between) and isinstance(x.expr, Column):
            literal(x.expr, [x.low], None if x.negated else ">=")
            literal(x.expr, [x.high], None if x.negated else "<=")
        elif isinstance(x, InSubquery) and isinstance(x.expr, Column) and isinstance(x.query, S.Select):
            e0 = x.query.items[0].expr
            if isinstance(e0, Column):
                une(resolve(x.expr.name), resolve(e0.name))

    def saida(n):
        while isinstance(n, (Distinct, Sort)) or (isinstance(n, Rename) and not eh_folha(n)):
            n = n.child
        return [it.expr for it in n.items] if isinstance(n, Projection) else []

    for _, no in nos(raiz):
        if isinstance(no, Join) and (no.kind == "NATURAL" or no.using):
            tl, tr = tabelas_sob(no.left), tabelas_sob(no.right)
            try:
                comuns = _comuns(no, esquema(no.left, cat), esquema(no.right, cat)) or []
            except ErroOtimizador:
                comuns = []
            for c in comuns:
                une([(k, c) for k in sorted(tl) if c in cols(k)], [(k, c) for k in sorted(tr) if c in cols(k)])
        elif isinstance(no, SetOp):
            for el, er in zip(saida(no.left), saida(no.right)):
                if isinstance(el, Column) and isinstance(er, Column):
                    une(resolve(el.name), resolve(er.name))

    # 3) congela (listas ordenadas: o sorteio fica reproduzível entre execuções)
    for x in pai:
        p.grupo[x] = acha(x)
    for x, g in p.grupo.items():
        p.lits_grupo.setdefault(g, set()).update(p.lits.get(x, ()))
    p.lits = {x: sorted(v, key=_k) for x, v in p.lits.items()}
    p.lits_grupo = {g: sorted(v, key=_k) for g, v in p.lits_grupo.items()}
    for x, rs in restricoes.items():               # valor alvo: o candidato que satisfaz mais filtros
        cands = [c for op, v in rs for c in _satisfaz(op, v)]
        if cands:
            p.alvo[x] = max(cands, key=lambda c: sum(_passa(op, v, c) for op, v in rs))
    return p


def _valor_coluna(t, c, dominio, perfil, rng):
    if rng.random() < P_NULL:
        return None
    if perfil is not None:
        g = perfil.grupo.get((t, c))
        if g is not None:                                  # chave de junção
            lits = perfil.lits_grupo.get(g)
            x = rng.random()
            if x < P_CHAVE or (not lits and x < 0.9):
                return rng.choice(CHAVES)
            if x < 0.9:
                return rng.choice(lits)
            return rng.choice(dominio)
        lits = perfil.lits.get((t, c))
        if lits and rng.random() < P_LITERAL:              # coluna com filtro
            return rng.choice(lits)
    return rng.choice(dominio)


def banco_aleatorio(cat, literais, rng, max_linhas=4, perfil=None, plantar=False):
    """Banco aleatório pequeno: {tabela: [linha, ...]}, cada linha um dict coluna → valor.

    Sem `perfil`, é o gerador original: 0 a max_linhas linhas por tabela e cada
    valor sorteado de [0, 1, 2] + literais (8% NULL). Com o perfil da consulta
    (perfil_consulta), as tabelas da consulta têm de 1 a max_linhas linhas (às
    vezes nenhuma), as chaves de junção vêm de CHAVES e as colunas com filtro
    recebem o literal do filtro em metade das linhas. Com plantar=True, cada
    tabela da consulta recebe ainda, numa posição aleatória, uma linha
    testemunha: mesma chave em cada grupo de junção e o valor alvo nas colunas
    com filtro, de modo que a consulta tende a devolver ao menos uma linha."""
    dominio = [0, 1, 2] + [v for v in literais if v not in (0, 1, 2)]
    plantar = plantar and perfil is not None
    if plantar:
        chave_do_grupo = {g: rng.choice(CHAVES) for g in sorted(set(perfil.grupo.values()))}
    db = {}
    for chave, (_, _, cols) in cat.tabelas.items():
        na_consulta = perfil is not None and chave in perfil.tabelas
        if not na_consulta:
            n = rng.randint(0, max_linhas)
        elif plantar:
            n = rng.randint(0, max_linhas - 1)
        else:
            n = 0 if rng.random() < P_TABELA_VAZIA else rng.randint(1, max_linhas)
        linhas = [{c: _valor_coluna(chave, c, dominio, perfil, rng) for c in cols} for _ in range(n)]
        if plantar and na_consulta:
            testemunha = {}
            for c in cols:
                g = perfil.grupo.get((chave, c))
                if g is not None:
                    testemunha[c] = chave_do_grupo[g]
                elif (chave, c) in perfil.alvo:
                    testemunha[c] = perfil.alvo[(chave, c)]
                else:
                    testemunha[c] = _valor_coluna(chave, c, dominio, perfil, rng)
            linhas.insert(rng.randint(0, len(linhas)), testemunha)
        db[chave] = linhas
    return db


def verificar_equivalencia(a, b, cat, testes=60, semente=0, literais=None, dirigido=True,
                           tentativas=10, estatisticas=None):
    """Executa as duas árvores em `testes` bancos aleatórios. → (ok, banco_contraexemplo)

    Com dirigido=True, os bancos seguem o perfil da consulta `a`. Em 3 de cada
    4 testes o banco leva linhas testemunha e é sorteado de novo (até
    `tentativas` vezes) até `a` devolver alguma linha; o 4º fica como sair,
    sem testemunha, para continuar testando casos com tabelas vazias e sem
    pares (agregação sem linhas, junções externas, NOT IN etc.).
    Se `estatisticas` for um dict, recebe {"testes": n, "nao_vazios": k}: em
    quantos bancos a consulta `a` devolveu alguma linha."""
    rng = random.Random(semente)
    literais = _literais_da_arvore(a) if literais is None else literais
    perfil = perfil_consulta(a, cat) if dirigido else None
    nao_vazios = 0
    for i in range(testes):
        exigir = dirigido and i % 4 != 0
        for _ in range(tentativas if exigir else 1):
            db = banco_aleatorio(cat, literais, rng, perfil=perfil, plantar=exigir)
            ra = avaliar_ra(a, db, cat)
            if ra[1]:
                break
        nao_vazios += bool(ra[1])
        if _normaliza(*ra) != _normaliza(*avaliar_ra(b, db, cat)):
            if estatisticas is not None:
                estatisticas.update(testes=i + 1, nao_vazios=nao_vazios)
            return False, db
    if estatisticas is not None:
        estatisticas.update(testes=testes, nao_vazios=nao_vazios)
    return True, None


# ═══════════════════════════════════════════════════════════════════════
# 10. Programação genética com DEAP
# ═══════════════════════════════════════════════════════════════════════

class ArvoreRA:
    """Indivíduo: uma expressão de AR + a lista de regras que a produziram."""

    def __init__(self, raiz, historico=()):
        self.raiz = raiz
        self.historico = list(historico)

    def __str__(self):
        return self.raiz.render()


# fitness lexicográfica: (custo estimado, nº de nós) — ambos minimizados
if not hasattr(creator, "FitnessRA"):
    creator.create("FitnessRA", base.Fitness, weights=(-1.0, -1.0))
if not hasattr(creator, "IndividuoRA"):
    creator.create("IndividuoRA", ArvoreRA, fitness=creator.FitnessRA)


def _clonar(ind):
    novo = creator.IndividuoRA(ind.raiz, ind.historico)   # as árvores são imutáveis: compartilhar é seguro
    if ind.fitness.valid:
        novo.fitness.values = ind.fitness.values
    return novo


def _mutar(ind, cat, max_passos):
    for _ in range(random.randint(1, max_passos)):
        r = aplicar_passo(ind.raiz, cat)
        if r is None:
            break
        nome, ind.raiz = r
        ind.historico.append(nome)
    return (ind,)


def _cruzar(a, b, cat, max_passos):
    r = cruzar_raizes(a.raiz, b.raiz, cat)
    if r is None:                       # sem subárvores equivalentes: vira mutação
        _mutar(a, cat, max_passos)
        _mutar(b, cat, max_passos)
    else:
        a.raiz, b.raiz = r
        a.historico.append("cruzamento: subárvore trocada por outra equivalente")
        b.historico.append("cruzamento: subárvore trocada por outra equivalente")
    return a, b


def _selecao(individuos, k, elite=2, torneio=3):
    return tools.selBest(individuos, elite) + tools.selTournament(individuos, k - elite, torneio)


@dataclass
class Resultado:
    original: RANode
    otimizada: RANode
    custo_original: float
    custo_otimizado: float
    historico: list
    logbook: object
    hall_da_fama: list
    verificada: object      # True / False / None (não verificada)
    testes: int
    catalogo: Catalogo
    bancos_nao_vazios: object = None   # em quantos dos bancos de teste a consulta deu alguma linha

    def sql(self, arvore=None) -> str:
        """SQL executável da expressão otimizada (ou de outra árvore)."""
        from ra2sql import ra_para_sql
        return ra_para_sql(self.otimizada if arvore is None else arvore, self.catalogo)

    @property
    def reducao(self):
        return 1.0 - self.custo_otimizado / self.custo_original if self.custo_original else 0.0

    def relatorio(self, latex=False):
        estilo = "latex" if latex else "unicode"
        if self.custo_otimizado and self.custo_original / self.custo_otimizado >= 10:
            ganho = f"≈ {self.custo_original / self.custo_otimizado:,.0f}× mais barata"
        else:
            ganho = f"redução de {100 * self.reducao:.1f}%"
        linhas = [
            f"Consulta original   (custo estimado ≈ {self.custo_original:,.0f} acessos a bloco)",
            "  " + self.original.render(estilo), "",
            _indenta(self.original.tree()), "",
            f"Expressão otimizada (custo estimado ≈ {self.custo_otimizado:,.0f}; {ganho})",
            "  " + self.otimizada.render(estilo), "",
            _indenta(self.otimizada.tree()), "",
        ]
        if self.historico:
            linhas.append("Regras aplicadas na linhagem do melhor indivíduo:")
            for nome, q in Counter(self.historico).most_common():
                linhas.append(f"  {q:3d}× {nome}")
            linhas.append("")
        nv = self.bancos_nao_vazios
        if self.verificada is True:
            linhas.append(f"✓ Equivalência confirmada executando as duas expressões em "
                          f"{self.testes} bancos de dados aleatórios"
                          + (f" ({nv} deles com resultado não vazio)." if nv is not None else "."))
            if nv is not None and nv < self.testes // 4:
                linhas.append("  Atenção: poucos bancos deram resultado não vazio; "
                              "nos vazios a comparação pouco testa.")
        elif self.verificada is False:
            linhas.append("✗ ATENÇÃO: as expressões deram resultados diferentes num banco aleatório!")
        elif isinstance(self.verificada, str):
            linhas.append(f"(verificação por execução não realizada: {self.verificada})")
        return "\n".join(linhas)


def _indenta(txt, p="    "):
    return "\n".join(p + l for l in txt.splitlines())


def otimizar(consulta, catalogo: Catalogo = None, *, geracoes=40, populacao=60, filhos_por_geracao=120,
             prob_cruzamento=0.3, prob_mutacao=0.7, passos_mutacao=3, passeio_inicial=12,
             semente=None, verificar=True, testes_verificacao=80, verbose=False) -> Resultado:
    """Otimiza uma consulta (SQL ou árvore do sql2ra) por programação genética."""
    cat = catalogo or CATALOGO_EXEMPLO
    if semente is not None:
        random.seed(semente)

    raiz = S.sql_to_ra_tree(consulta) if isinstance(consulta, str) else consulta
    _marca_folhas(raiz)
    try:
        _valida(raiz, cat)
    except _Invalida as e:
        raise ErroOtimizador(f"Consulta inválida para o catálogo: {e}") from None

    cache = {}

    def avaliar(ind):
        chave = ind.raiz.render()
        if chave not in cache:
            cache[chave] = (custo(ind.raiz, cat), float(tamanho(ind.raiz)))
        return cache[chave]

    tb = base.Toolbox()
    tb.register("evaluate", avaliar)
    tb.register("mate", _cruzar, cat=cat, max_passos=passos_mutacao)
    tb.register("mutate", _mutar, cat=cat, max_passos=passos_mutacao)
    tb.register("select", _selecao)
    tb.register("clone", _clonar)

    # população inicial: a consulta original + passeios aleatórios pelas regras
    pop = [creator.IndividuoRA(raiz)]
    while len(pop) < populacao:
        ind = creator.IndividuoRA(raiz)
        _mutar(ind, cat, passeio_inicial)
        pop.append(ind)

    hof = tools.HallOfFame(5, similar=lambda x, y: x.raiz.render() == y.raiz.render())
    stats = tools.Statistics(lambda ind: ind.fitness.values[0])
    stats.register("min", min)
    stats.register("média", lambda xs: sum(xs) / len(xs))

    pop, log = algorithms.eaMuPlusLambda(pop, tb, mu=populacao, lambda_=filhos_por_geracao,
                                         cxpb=prob_cruzamento, mutpb=prob_mutacao, ngen=geracoes,
                                         stats=stats, halloffame=hof, verbose=verbose)
    melhor = hof[0]

    verificada, est = None, {}
    if verificar:
        try:
            verificada, _ = verificar_equivalencia(raiz, melhor.raiz, cat, testes_verificacao,
                                                   estatisticas=est)
        except ErroOtimizador as e:
            verificada = str(e)

    return Resultado(raiz, melhor.raiz, custo(raiz, cat), custo(melhor.raiz, cat), melhor.historico,
                     log, list(hof), verificada, testes_verificacao, cat, est.get("nao_vazios"))


# ═══════════════════════════════════════════════════════════════════════
# 11. Testes das regras
# ═══════════════════════════════════════════════════════════════════════

CONSULTAS_EXEMPLO = [
    # Slides 15–20 (banco): agência no Brooklyn / saldo > 1000
    "SELECT nome_cliente FROM agencia NATURAL JOIN conta NATURAL JOIN depositante "
    "WHERE cidade_agencia = 'Brooklyn'",
    "SELECT nome_cliente FROM agencia NATURAL JOIN conta NATURAL JOIN depositante "
    "WHERE cidade_agencia = 'Brooklyn' AND saldo > 1000",
    "SELECT d.nome_cliente FROM depositante d, conta c, agencia a "
    "WHERE a.nome_agencia = c.nome_agencia AND c.numero_conta = d.numero_conta "
    "AND a.cidade_agencia = 'Brooklyn' AND c.saldo > 1000",
    # Escola (sql2ra.py)
    "SELECT a.nome, d.titulo FROM aluno a, matricula m, disciplina d "
    "WHERE a.id = m.aluno_id AND m.disc_id = d.id AND d.creditos >= 4 AND a.curso = 'CC'",
    "SELECT a.curso, COUNT(*) AS total FROM aluno a JOIN matricula m ON a.id = m.aluno_id "
    "WHERE m.nota >= 7 GROUP BY a.curso HAVING a.curso <> 'SI' AND COUNT(*) > 10",
    "SELECT t.nome FROM (SELECT nome, idade, curso FROM aluno) AS t WHERE t.idade > 30 AND t.curso = 'CC'",
]

_TESTES_EXTRA = [
    "SELECT p.nome, d.titulo FROM professor p LEFT JOIN disciplina d ON p.id = d.prof_id WHERE p.id < 50",
    "SELECT * FROM (SELECT nome FROM professor UNION SELECT nome FROM aluno) AS u WHERE u.nome LIKE 'A%'",
    "SELECT a.nome FROM aluno a WHERE a.idade > 20 AND EXISTS "
    "(SELECT * FROM matricula m WHERE m.aluno_id = a.id AND m.nota = 10)",
    "SELECT nome FROM aluno WHERE id NOT IN (SELECT aluno_id FROM matricula) AND curso = 'CC'",
    "SELECT nome, salario * 1.1 AS novo FROM funcionario WHERE NOT (dept = 5 OR salario < 1000)",
    "SELECT DISTINCT a.nome FROM aluno a, matricula m WHERE a.id = m.aluno_id ORDER BY a.nome",
    "SELECT aluno.nome, curso FROM aluno JOIN professor USING (id) WHERE id < 50 AND curso = 'CC'",
    "SELECT a.nome, p.nome FROM aluno a LEFT JOIN professor p USING (id) WHERE a.idade > 30",
    "SELECT nome_cliente, saldo FROM depositante NATURAL JOIN conta NATURAL JOIN agencia "
    "NATURAL JOIN cliente WHERE cidade_cliente = cidade_agencia AND saldo > 1000",
] + list(S.EXEMPLOS)


def testar_regras(consultas=None, cat=None, passos=120, testes=12, semente=0, saida=print):
    """Passeio aleatório pelas regras: cada passo é executado contra a consulta original."""
    cat = cat or CATALOGO_EXEMPLO
    consultas = consultas or (CONSULTAS_EXEMPLO + _TESTES_EXTRA)
    rng = random.Random(semente)
    uso, falhas, ignoradas = Counter(), 0, 0
    bancos = Counter()

    def verifica(a, b, **kw):
        est = {}
        ok, db = verificar_equivalencia(a, b, cat, testes, estatisticas=est, **kw)
        bancos["testes"] += est.get("testes", 0)
        bancos["nao_vazios"] += est.get("nao_vazios", 0)
        return ok, db

    for sql in consultas:
        try:
            raiz = S.sql_to_ra_tree(sql)
            _marca_folhas(raiz)
            _valida(raiz, cat)
        except (_Invalida, ErroOtimizador) as e:
            ignoradas += 1
            saida(f"(ignorada: {sql[:60]}… — {e})")
            continue
        lits = _literais_da_arvore(raiz)
        atual, visitados = raiz, [raiz]
        for k in range(passos):
            if k % 10 == 0:          # de tempos em tempos verifica TODAS as reescritas possíveis
                for nome, cam, novo in candidatos(atual, cat):
                    nova = substituir(atual, cam, novo)
                    if not valido(nova, cat):
                        continue
                    uso[nome] += 1
                    ok, _ = verifica(raiz, nova, semente=k, literais=lits)
                    if not ok:
                        falhas += 1
                        saida(f"✗ FALHA na regra '{nome}'\n  SQL:   {sql}\n  antes: {atual.render()}\n"
                              f"  depois: {nova.render()}")
            r = aplicar_passo(atual, cat, rng)
            if r is None:
                break
            nome, nova = r
            uso[nome] += 1
            ok, db = verifica(raiz, nova, semente=k, literais=lits)
            if not ok:
                falhas += 1
                saida(f"✗ FALHA na regra '{nome}'\n  SQL:   {sql}\n  antes: {atual.render()}\n"
                      f"  depois: {nova.render()}")
                break
            atual = nova
            visitados.append(nova)
        # cruzamentos entre árvores visitadas
        for _ in range(20):
            a, b = rng.sample(visitados, 2) if len(visitados) > 1 else (raiz, raiz)
            r = cruzar_raizes(a, b, cat, rng)
            if r:
                uso["cruzamento"] += 1
                for nova in r:
                    ok, _ = verifica(raiz, nova, literais=lits)
                    if not ok:
                        falhas += 1
                        saida(f"✗ FALHA no cruzamento\n  SQL: {sql}\n  {nova.render()}")
    saida("\nRegras exercitadas (passos verificados por execução):")
    for nome, q in uso.most_common():
        saida(f"  {q:5d}  {nome}")
    if bancos["testes"]:
        saida(f"\nBancos com resultado não vazio: {bancos['nao_vazios']} de {bancos['testes']} "
              f"({100 * bancos['nao_vazios'] / bancos['testes']:.0f}%)")
    saida(f"\n{'✓ nenhuma falha' if not falhas else f'✗ {falhas} falha(s)'} "
          f"em {len(consultas) - ignoradas} consultas")
    return falhas == 0


# ═══════════════════════════════════════════════════════════════════════
# 12. Linha de comando
# ═══════════════════════════════════════════════════════════════════════

def main(argv=None):
    ap = argparse.ArgumentParser(description="Otimiza consultas SQL/AR por programação genética (DEAP).")
    ap.add_argument("sql", nargs="?", help="consulta SQL (entre aspas)")
    ap.add_argument("--catalogo", help="arquivo JSON com tabelas e estatísticas")
    ap.add_argument("--geracoes", type=int, default=40)
    ap.add_argument("--populacao", type=int, default=60)
    ap.add_argument("--semente", type=int, default=None)
    ap.add_argument("--latex", action="store_true", help="expressões em LaTeX")
    ap.add_argument("--sql", action="store_true", help="mostra também o SQL executável da expressão otimizada")
    ap.add_argument("--saida-sql", metavar="ARQUIVO", help="grava o SQL otimizado num arquivo .sql")
    ap.add_argument("--verbose", action="store_true", help="mostra o log de cada geração")
    ap.add_argument("--exemplos", action="store_true", help="otimiza as consultas de exemplo (slides)")
    ap.add_argument("--testar", action="store_true", help="testa todas as regras por execução")
    args = ap.parse_args(argv)

    cat = Catalogo.de_json(args.catalogo) if args.catalogo else CATALOGO_EXEMPLO
    try:
        if args.testar:
            return 0 if testar_regras(cat=None if not args.catalogo else cat) else 1
        consultas = CONSULTAS_EXEMPLO if args.exemplos else ([args.sql] if args.sql else [])
        if not consultas:
            ap.print_help()
            return 0
        for sql in consultas:
            print("SQL:", sql)
            print("=" * 78)
            res = otimizar(sql, cat, geracoes=args.geracoes, populacao=args.populacao,
                           semente=args.semente, verbose=args.verbose)
            print(res.relatorio(latex=args.latex))
            if args.sql or args.saida_sql:
                codigo = res.sql()
                if args.sql:
                    print("\nSQL equivalente à expressão otimizada:\n")
                    print(codigo)
                if args.saida_sql:
                    with open(args.saida_sql, "a" if args.exemplos else "w", encoding="utf-8") as f:
                        f.write(f"-- {sql}\n{codigo}\n\n")
                    print(f"\nSQL gravado em {args.saida_sql}")
            print("-" * 78, "\n")
    except (ErroOtimizador, S.SQLSyntaxError) as e:
        print("Erro:", e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
