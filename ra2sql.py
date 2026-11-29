#!/usr/bin/env python3
"""
ra2sql.py — Converte uma expressão de álgebra relacional (árvore de nós do
sql2ra.py, como a que o otimizador_ra.py devolve) em SQL executável.

Cada operador vira um SELECT; operadores aninhados viram subconsultas no
FROM, de modo que a estrutura da árvore (ordem das junções, seleções e
projeções antecipadas) fica explícita no SQL. Para ficar legível, uma
sequência π(σ(...σ(E))) ou γ(σ(...(E))) vira um único SELECT ... WHERE.

    from ra2sql import ra_para_sql
    print(ra_para_sql(res.otimizada, catalogo))

ou pela linha de comando, junto com o otimizador:

    python otimizador_ra.py --sql "SELECT ..."
"""
from __future__ import annotations

import re
import sys
from collections import Counter

from sql2ra import (BinOp, Between, Column, Distinct, Exists, Func, Grouping, InList,
                    InSubquery, IsNull, Join, Literal, Product, Projection, Relation, Rename,
                    Selection, SetOp, Sort, Star, SubqueryExpr, UnaryOp)


# As funções de esquema vêm do otimizador_ra.py, mas são buscadas só na hora do uso.
# Assim não há importação circular: o otimizador pode importar este módulo no topo
# (from ra2sql import ra_para_sql) e este módulo não precisa importá-lo ao carregar.
def _ot():
    m = sys.modules.get("otimizador_ra")
    if m is None:
        principal = sys.modules.get("__main__")
        if principal is not None and hasattr(principal, "_plano_mescla"):
            return principal          # rodando "python otimizador_ra.py"
        import otimizador_ra as m
    return m


def casar(*a):
    return _ot().casar(*a)


def esquema(*a):
    return _ot().esquema(*a)


def conjuncoes(*a):
    return _ot().conjuncoes(*a)


def _comuns(*a):
    return _ot()._comuns(*a)


def _plano_mescla(*a):
    return _ot()._plano_mescla(*a)


def _sub_ra(*a):
    return _ot()._sub_ra(*a)


def ErroOtimizador(msg):
    return _ot().ErroOtimizador(msg)

RESERVADAS = {
    "ALL", "AND", "ANY", "AS", "ASC", "BETWEEN", "BY", "CASE", "CAST", "CHECK", "COLUMN",
    "CONSTRAINT", "CREATE", "CROSS", "CURRENT_DATE", "DEFAULT", "DESC", "DISTINCT", "ELSE",
    "END", "EXCEPT", "EXISTS", "FALSE", "FOR", "FOREIGN", "FROM", "FULL", "GROUP", "HAVING",
    "IN", "INNER", "INTERSECT", "INTO", "IS", "JOIN", "KEY", "LEFT", "LIKE", "LIMIT", "NATURAL",
    "NOT", "NULL", "OFFSET", "ON", "OR", "ORDER", "OUTER", "PRIMARY", "REFERENCES", "RIGHT",
    "SELECT", "TABLE", "THEN", "TO", "TRUE", "UNION", "UNIQUE", "USER", "USING", "VALUES",
    "WHEN", "WHERE", "WITH",
}

# precedência dos operadores em SQL (para pôr só os parênteses necessários)
_PREC = {"OR": 1, "AND": 2, "=": 4, "<>": 4, "<": 4, ">": 4, "<=": 4, ">=": 4,
         "LIKE": 4, "NOT LIKE": 4, "+": 5, "-": 5, "||": 5, "*": 6, "/": 6}


def _prec(e) -> int:
    if isinstance(e, BinOp):
        return _PREC[e.op]
    if isinstance(e, UnaryOp) and e.op == "NOT":
        return 3
    if isinstance(e, (InList, InSubquery, Between, IsNull)):
        return 4
    return 10


def q(nome: str) -> str:
    """Identificador SQL, entre aspas só quando necessário."""
    if re.fullmatch(r"[a-z_][a-z0-9_]*", nome) and nome.upper() not in RESERVADAS:
        return nome
    return '"' + nome.replace('"', '""') + '"'


def _indenta(txt: str, n: int = 4) -> str:
    return "\n".join(" " * n + l for l in txt.splitlines())


class _GeradorSQL:
    def __init__(self, cat):
        self.cat = cat
        self.k = 0

    # ── utilitários ──
    def _alias(self) -> str:
        self.k += 1
        return f"t{self.k}"

    @staticmethod
    def _nomes(esq):
        """Nomes únicos e válidos para as colunas de saída de um nó."""
        cont = Counter(a.nome for a in esq)
        out, usados = [], set()
        for a in esq:
            base = a.nome
            if cont[a.nome] > 1 and a.quals:
                base = f"{sorted(a.quals, key=len)[0]}_{a.nome}"
            base = re.sub(r"\W+", "_", base).strip("_").lower() or "col"
            if base[0].isdigit():
                base = "c_" + base
            nome, i = base, 2
            while nome in usados:
                nome, i = f"{base}_{i}", i + 1
            usados.add(nome)
            out.append(nome)
        return out

    @staticmethod
    def _from(texto, tabela, alias):
        if tabela:
            return f"{texto} AS {alias}"
        return f"(\n{_indenta(texto)}\n) AS {alias}"

    @staticmethod
    def _item(expr_sql, nome):
        return expr_sql if expr_sql.endswith("." + q(nome)) or expr_sql == q(nome) else f"{expr_sql} AS {q(nome)}"

    def _resolvedor(self, partes, fora):
        """partes: [(alias, esquema, nomes_físicos)] na ordem do esquema concatenado."""
        esq = [a for _, e, _ in partes for a in e]
        fis = [(al, nm) for al, _, ns in partes for nm in ns]

        def res(nome):
            m = casar(nome, esq)
            if m:
                al, nm = fis[m[0]]
                return f"{al}.{q(nm)}"
            if fora is not None:
                return fora(nome)
            raise ErroOtimizador(f"coluna {nome!r} não encontrada ao gerar o SQL")
        return res

    # ── expressões ──
    def expr(self, e, res) -> str:
        x = lambda y: self.expr(y, res)

        def filho(c, p, direita=False):
            s = x(c)
            pc = _prec(c)
            if pc < p or (direita and pc == p and (p == 4 or (isinstance(e, BinOp) and e.op in ("-", "/")))):
                s = f"({s})"
            return s

        if isinstance(e, Column):
            return res(e.name)
        if isinstance(e, Literal):
            return e.value
        if isinstance(e, Star):
            return "*"
        if isinstance(e, BinOp):
            p = _PREC[e.op]
            return f"{filho(e.left, p)} {e.op} {filho(e.right, p, True)}"
        if isinstance(e, UnaryOp):
            if e.op == "NOT":
                return f"NOT {filho(e.operand, 3)}"
            return f"-{filho(e.operand, 7)}"
        if isinstance(e, InList):
            vals = ", ".join(x(v) for v in e.values)
            return f"{filho(e.expr, 5)} {'NOT IN' if e.negated else 'IN'} ({vals})"
        if isinstance(e, Between):
            return (f"{filho(e.expr, 5)} {'NOT ' if e.negated else ''}BETWEEN "
                    f"{filho(e.low, 5)} AND {filho(e.high, 5)}")
        if isinstance(e, IsNull):
            return f"{filho(e.expr, 5)} IS {'NOT ' if e.negated else ''}NULL"
        if isinstance(e, Func):
            args = ", ".join(x(a) for a in e.args)
            return f"{e.name}({'DISTINCT ' if e.distinct else ''}{args})"
        if isinstance(e, InSubquery):
            return f"{filho(e.expr, 5)} {'NOT IN' if e.negated else 'IN'} {self._subconsulta(e.query, res)}"
        if isinstance(e, Exists):
            return f"{'NOT ' if e.negated else ''}EXISTS {self._subconsulta(e.query, res)}"
        if isinstance(e, SubqueryExpr):
            return self._subconsulta(e.query, res)
        raise ErroOtimizador(f"expressão não suportada na geração de SQL: {e!r}")

    def _subconsulta(self, consulta, res):
        # subconsultas (EXISTS/IN) podem citar colunas da consulta externa: `res` resolve essas
        return f"(\n{_indenta(self.comando(_sub_ra(consulta), res))}\n)"

    # ── nós ──
    def comando(self, n, fora=None) -> str:
        """Um SELECT completo para o nó n."""
        texto, _, tabela = self.gerar(n, fora)
        return f"SELECT *\nFROM {texto}" if tabela else texto

    @staticmethod
    def _cadeia_sigma(n):
        conds = []
        while isinstance(n, Selection):
            conds.append(n.condition)
            n = n.child
        return conds, n

    def _base_com_where(self, n, fora):
        """Desce uma cadeia de σ: devolve (FROM, WHERE, resolvedor)."""
        conds, base = self._cadeia_sigma(n)
        texto, nomes, tabela = self.gerar(base, fora)
        t = self._alias()
        res = self._resolvedor([(t, esquema(base, self.cat), nomes)], fora)
        cs = [c for cj in reversed(conds) for c in conjuncoes(cj)]
        where = " AND ".join(f"({self.expr(c, res)})" if len(cs) > 1 and _prec(c) < 2 else self.expr(c, res)
                             for c in cs)
        return self._from(texto, tabela, t), where, res, esquema(base, self.cat), nomes, t

    def gerar(self, n, fora=None):
        """→ (texto, nomes das colunas de saída alinhados ao esquema, é_nome_de_tabela)"""
        cat = self.cat
        if isinstance(n, Relation):
            _, _, cols = cat.tabela(n.name)
            return ".".join(q(p) for p in n.name.split(".")), list(cols), True

        if isinstance(n, Rename):
            return self.gerar(n.child, fora)

        if isinstance(n, (Projection, Distinct)) and (isinstance(n, Projection) or isinstance(n.child, Projection)):
            distinto = isinstance(n, Distinct)
            p = n.child if distinto else n
            frm, where, res, esq_b, nomes_b, t = self._base_com_where(p.child, fora)
            saida = self._nomes(esquema(p, cat))
            itens, k = [], 0
            for it in p.items:
                if isinstance(it.expr, Star):
                    for i, a in enumerate(esq_b):
                        if it.expr.table is None or it.expr.table in a.quals:
                            itens.append(self._item(f"{t}.{q(nomes_b[i])}", saida[k]))
                            k += 1
                else:
                    itens.append(self._item(self.expr(it.expr, res), saida[k]))
                    k += 1
            sql = f"SELECT {'DISTINCT ' if distinto else ''}" + ",\n       ".join(itens) + f"\nFROM {frm}"
            if where:
                sql += f"\nWHERE {where}"
            return sql, saida, False

        if isinstance(n, Selection):
            frm, where, _, _, nomes_b, _ = self._base_com_where(n, fora)
            return f"SELECT *\nFROM {frm}\nWHERE {where}", nomes_b, False

        if isinstance(n, Distinct):
            texto, nomes, tabela = self.gerar(n.child, fora)
            return f"SELECT DISTINCT *\nFROM {self._from(texto, tabela, self._alias())}", nomes, False

        if isinstance(n, Grouping):
            frm, where, res, _, _, _ = self._base_com_where(n.child, fora)
            saida = self._nomes(esquema(n, cat))
            grupos = [self.expr(g, res) for g in n.group_by]
            aggs = [self.expr(f, res) for f, _ in n.aggregates]
            itens = [self._item(s, nm) for s, nm in zip(grupos + aggs, saida)]
            sql = "SELECT " + ",\n       ".join(itens) + f"\nFROM {frm}"
            if where:
                sql += f"\nWHERE {where}"
            if grupos:
                sql += "\nGROUP BY " + ", ".join(grupos)
            return sql, saida, False

        if isinstance(n, Sort):
            texto, nomes, tabela = self.gerar(n.child, fora)
            t = self._alias()
            res = self._resolvedor([(t, esquema(n.child, cat), nomes)], fora)
            chaves = ", ".join(self.expr(k.expr, res) + (" DESC" if k.desc else "") for k in n.keys)
            return f"SELECT *\nFROM {self._from(texto, tabela, t)}\nORDER BY {chaves}", nomes, False

        if isinstance(n, (Product, Join)):
            tl, nl, bl = self.gerar(n.left, fora)
            tr, nr, br = self.gerar(n.right, fora)
            ta, tb = self._alias(), self._alias()
            l, r = esquema(n.left, cat), esquema(n.right, cat)
            saida = self._nomes(esquema(n, cat))
            esq_from, dir_from = self._from(tl, bl, ta), self._from(tr, br, tb)
            comuns = _comuns(n, l, r) if isinstance(n, Join) else None

            if comuns is None:
                origens = [f"{ta}.{q(c)}" for c in nl] + [f"{tb}.{q(c)}" for c in nr]
                if isinstance(n, Product):
                    juncao = f"{esq_from}\nCROSS JOIN {dir_from}"
                else:
                    res = self._resolvedor([(ta, l, nl), (tb, r, nr)], fora)
                    kw = {"INNER": "JOIN", "LEFT": "LEFT JOIN", "RIGHT": "RIGHT JOIN", "FULL": "FULL JOIN"}[n.kind]
                    juncao = f"{esq_from}\n{kw} {dir_from}\n  ON {self.expr(n.condition, res)}"
            else:                      # NATURAL / USING → igualdades explícitas no ON
                origens, pares = [], []
                for i, j in _plano_mescla(l, r, comuns):
                    if i is not None and j is not None:
                        a, b = f"{ta}.{q(nl[i])}", f"{tb}.{q(nr[j])}"
                        pares.append(f"{a} = {b}")
                        origens.append({"RIGHT": b, "FULL": f"COALESCE({a}, {b})"}.get(n.kind, a))
                    else:
                        origens.append(f"{ta}.{q(nl[i])}" if i is not None else f"{tb}.{q(nr[j])}")
                kw = {"LEFT": "LEFT JOIN", "RIGHT": "RIGHT JOIN", "FULL": "FULL JOIN"}.get(n.kind, "JOIN")
                if pares:
                    juncao = f"{esq_from}\n{kw} {dir_from}\n  ON " + " AND ".join(pares)
                else:
                    juncao = f"{esq_from}\nCROSS JOIN {dir_from}"
            itens = [self._item(o, s) for o, s in zip(origens, saida)]
            return "SELECT " + ",\n       ".join(itens) + f"\nFROM {juncao}", saida, False

        if isinstance(n, SetOp):
            tl, nl, bl = self.gerar(n.left, fora)
            tr, _, br = self.gerar(n.right, fora)
            op = {"UNION": "UNION", "INTERSECT": "INTERSECT", "EXCEPT": "EXCEPT"}[n.operation]
            sql = (f"SELECT * FROM {self._from(tl, bl, self._alias())}\n"
                   f"{op}{' ALL' if n.all else ''}\n"
                   f"SELECT * FROM {self._from(tr, br, self._alias())}")
            return sql, nl, False

        raise ErroOtimizador(f"Nó não suportado na geração de SQL: {type(n).__name__}")


def ra_para_sql(raiz, catalogo=None) -> str:
    """SQL executável equivalente à expressão de álgebra relacional `raiz`."""
    return _GeradorSQL(catalogo or _ot().CATALOGO_EXEMPLO).comando(raiz) + ";"


if __name__ == "__main__":
    import sys
    import sql2ra
    sql = sys.argv[1] if len(sys.argv) > 1 else sql2ra.EXEMPLOS[3]
    print(ra_para_sql(sql2ra.sql_to_ra_tree(sql)))
