#!/usr/bin/env python3
"""
sql2ra.py — Conversor de SQL para Álgebra Relacional.

Uso como biblioteca:
    from sql2ra import sql_to_ra, sql_to_tree, sql_to_latex
    print(sql_to_ra("SELECT nome FROM aluno WHERE idade > 18"))
    # π[nome](σ[idade > 18](aluno))

Uso na linha de comando:
    python sql2ra.py "SELECT nome FROM aluno WHERE idade > 18"
    python sql2ra.py --arvore "SELECT ..."     # mostra a árvore da consulta
    python sql2ra.py --latex  "SELECT ..."     # saída em LaTeX
    python sql2ra.py --exemplos                # roda os exemplos embutidos
    python sql2ra.py                           # modo interativo

Suporte de SQL:
    SELECT [DISTINCT] ... FROM ... [WHERE] [GROUP BY] [HAVING] [ORDER BY]
    Aliases de tabela e de coluna (AS opcional), t.*, subconsultas no FROM
    JOIN / INNER / LEFT / RIGHT / FULL [OUTER] JOIN ... ON | USING
    NATURAL JOIN, CROSS JOIN, produto cartesiano com vírgula
    AND, OR, NOT, =, <>, !=, <, >, <=, >=, LIKE, BETWEEN, IN, IS [NOT] NULL
    EXISTS / IN com subconsulta, funções de agregação COUNT/SUM/AVG/MIN/MAX
    UNION, INTERSECT, EXCEPT (MINUS)

Ordem de tradução (padrão dos livros-texto):
    FROM → × / ⋈ / ρ
    WHERE → σ
    GROUP BY + agregações → γ
    HAVING → σ
    SELECT → π  (projeção generalizada: expr → alias)
    DISTINCT → δ
    ORDER BY → τ
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from typing import List, Optional


class SQLSyntaxError(Exception):
    """Erro de sintaxe ao analisar a consulta SQL."""


# ═══════════════════════════════════════════════════════════════════════
# 1. Tokenizador
# ═══════════════════════════════════════════════════════════════════════

KEYWORDS = {
    "SELECT", "DISTINCT", "ALL", "FROM", "WHERE", "GROUP", "BY", "HAVING",
    "ORDER", "ASC", "DESC", "AS", "AND", "OR", "NOT", "IN", "IS", "NULL",
    "LIKE", "BETWEEN", "EXISTS", "JOIN", "INNER", "LEFT", "RIGHT", "FULL",
    "OUTER", "CROSS", "NATURAL", "ON", "USING", "UNION", "INTERSECT",
    "EXCEPT", "MINUS", "TRUE", "FALSE", "LIMIT", "OFFSET",
}


@dataclass
class Token:
    type: str      # kw | ident | number | string | op | punct | eof
    value: object
    pos: int = 0


_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+|--[^\n]*)
  | (?P<string>'(?:[^']|'')*')
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<op><=|>=|<>|!=|\|\||=|<|>)
  | (?P<punct>[(),;*.+\-/])
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*|"[^"]+"|`[^`]+`|\[[^\]]+\])
""", re.VERBOSE)


def tokenize(sql: str) -> List[Token]:
    tokens, pos = [], 0
    while pos < len(sql):
        m = _TOKEN_RE.match(sql, pos)
        if not m:
            raise SQLSyntaxError(f"Caractere inesperado {sql[pos]!r} na posição {pos}")
        kind, text = m.lastgroup, m.group()
        if kind == "ident":
            if text[0] in '"`[':
                tokens.append(Token("ident", text[1:-1], pos))
            elif text.upper() in KEYWORDS:
                tokens.append(Token("kw", text.upper(), pos))
            else:
                tokens.append(Token("ident", text, pos))
        elif kind != "ws":
            tokens.append(Token(kind, text, pos))
        pos = m.end()
    tokens.append(Token("eof", None, pos))
    return tokens


# ═══════════════════════════════════════════════════════════════════════
# 2. AST do SQL
# ═══════════════════════════════════════════════════════════════════════

# ── Expressões ──
@dataclass
class Column:
    name: str

@dataclass
class Literal:
    value: str

@dataclass
class Star:
    table: Optional[str] = None

@dataclass
class Func:
    name: str
    args: list
    distinct: bool = False

@dataclass
class BinOp:
    op: str
    left: object
    right: object

@dataclass
class UnaryOp:
    op: str
    operand: object

@dataclass
class InList:
    expr: object
    values: list
    negated: bool = False

@dataclass
class InSubquery:
    expr: object
    query: object
    negated: bool = False

@dataclass
class Between:
    expr: object
    low: object
    high: object
    negated: bool = False

@dataclass
class IsNull:
    expr: object
    negated: bool = False

@dataclass
class Exists:
    query: object
    negated: bool = False

@dataclass
class SubqueryExpr:
    query: object

# ── Consultas ──
@dataclass
class SelectItem:
    expr: object
    alias: Optional[str] = None

@dataclass
class OrderItem:
    expr: object
    desc: bool = False

@dataclass
class Select:
    distinct: bool
    items: List[SelectItem]
    from_: list
    where: object = None
    group_by: list = field(default_factory=list)
    having: object = None
    order_by: List[OrderItem] = field(default_factory=list)

@dataclass
class SetOperation:
    op: str          # UNION | INTERSECT | EXCEPT
    all: bool
    left: object
    right: object

@dataclass
class TableName:
    name: str
    alias: Optional[str] = None

@dataclass
class DerivedTable:
    query: object
    alias: str

@dataclass
class JoinClause:
    kind: str        # INNER | LEFT | RIGHT | FULL | CROSS | NATURAL
    left: object
    right: object
    condition: object = None
    using: Optional[List[str]] = None


# ═══════════════════════════════════════════════════════════════════════
# 3. Parser (descendente recursivo)
# ═══════════════════════════════════════════════════════════════════════

COMPARISON_OPS = {"=", "<>", "!=", "<", ">", "<=", ">="}
JOIN_STARTERS = ("JOIN", "INNER", "LEFT", "RIGHT", "FULL", "CROSS", "NATURAL")


class Parser:
    def __init__(self, sql: str):
        self.tokens = tokenize(sql)
        self.i = 0

    # ── utilitários ──
    def peek(self, k=0) -> Token:
        return self.tokens[min(self.i + k, len(self.tokens) - 1)]

    def advance(self) -> Token:
        t = self.tokens[self.i]
        if t.type != "eof":
            self.i += 1
        return t

    def is_kw(self, *kws, k=0) -> bool:
        t = self.peek(k)
        return t.type == "kw" and t.value in kws

    def is_(self, type_, value=None, k=0) -> bool:
        t = self.peek(k)
        return t.type == type_ and (value is None or t.value == value)

    def accept_kw(self, *kws):
        return self.advance().value if self.is_kw(*kws) else None

    def accept(self, type_, value=None):
        return self.advance() if self.is_(type_, value) else None

    def expect_kw(self, kw):
        if not self.is_kw(kw):
            self.error(f"Esperado {kw}")
        return self.advance()

    def expect(self, type_, value=None):
        if not self.is_(type_, value):
            self.error(f"Esperado {value!r}" if value else f"Esperado {type_}")
        return self.advance()

    def error(self, msg):
        t = self.peek()
        found = "fim da consulta" if t.type == "eof" else repr(t.value)
        raise SQLSyntaxError(f"{msg}; encontrado {found} (posição {t.pos})")

    # ── consulta ──
    def parse(self):
        q = self.parse_query()
        self.accept("punct", ";")
        if not self.is_("eof"):
            self.error("Fim da consulta esperado")
        return q

    def parse_query(self):
        left = self.parse_query_term()
        while self.is_kw("UNION", "INTERSECT", "EXCEPT", "MINUS"):
            op = self.advance().value
            op = "EXCEPT" if op == "MINUS" else op
            all_ = bool(self.accept_kw("ALL"))
            self.accept_kw("DISTINCT")
            right = self.parse_query_term()
            left = SetOperation(op, all_, left, right)
        return left

    def parse_query_term(self):
        if self.accept("punct", "("):
            q = self.parse_query()
            self.expect("punct", ")")
            return q
        return self.parse_select()

    def parse_select(self):
        self.expect_kw("SELECT")
        distinct = bool(self.accept_kw("DISTINCT"))
        if not distinct:
            self.accept_kw("ALL")

        items = [self.parse_select_item()]
        while self.accept("punct", ","):
            items.append(self.parse_select_item())

        self.expect_kw("FROM")
        from_ = [self.parse_table_ref()]
        while self.accept("punct", ","):
            from_.append(self.parse_table_ref())

        where = self.parse_condition() if self.accept_kw("WHERE") else None

        group_by = []
        if self.accept_kw("GROUP"):
            self.expect_kw("BY")
            group_by = self.parse_expr_list()

        having = self.parse_condition() if self.accept_kw("HAVING") else None

        order_by = []
        if self.accept_kw("ORDER"):
            self.expect_kw("BY")
            while True:
                e = self.parse_expr()
                desc = bool(self.accept_kw("DESC"))
                if not desc:
                    self.accept_kw("ASC")
                order_by.append(OrderItem(e, desc))
                if not self.accept("punct", ","):
                    break

        if self.is_kw("LIMIT", "OFFSET"):
            self.error("LIMIT/OFFSET não têm equivalente na álgebra relacional")

        return Select(distinct, items, from_, where, group_by, having, order_by)

    def parse_select_item(self):
        if self.accept("punct", "*"):
            return SelectItem(Star())
        expr = self.parse_expr()
        return SelectItem(expr, self.parse_alias())

    def parse_alias(self):
        if self.accept_kw("AS"):
            return self.expect("ident").value
        if self.is_("ident"):
            return self.advance().value
        return None

    # ── FROM ──
    def parse_table_ref(self):
        left = self.parse_table_primary()
        while self.is_kw(*JOIN_STARTERS):
            if self.accept_kw("NATURAL"):
                kind = "NATURAL"
                self.accept_kw("INNER")
            elif self.accept_kw("CROSS"):
                kind = "CROSS"
            elif self.accept_kw("INNER"):
                kind = "INNER"
            elif self.is_kw("LEFT", "RIGHT", "FULL"):
                kind = self.advance().value
                self.accept_kw("OUTER")
            else:
                kind = "INNER"
            self.expect_kw("JOIN")
            right = self.parse_table_primary()

            cond = using = None
            if kind in ("INNER", "LEFT", "RIGHT", "FULL"):
                if self.accept_kw("ON"):
                    cond = self.parse_condition()
                elif self.accept_kw("USING"):
                    self.expect("punct", "(")
                    using = [self.expect("ident").value]
                    while self.accept("punct", ","):
                        using.append(self.expect("ident").value)
                    self.expect("punct", ")")
                else:
                    self.error("Esperado ON ou USING após JOIN")
            left = JoinClause(kind, left, right, cond, using)
        return left

    def parse_table_primary(self):
        if self.accept("punct", "("):
            if self.is_kw("SELECT") or self.is_("punct", "("):
                q = self.parse_query()
                self.expect("punct", ")")
                alias = self.parse_alias()
                if alias is None:
                    self.error("Subconsulta no FROM precisa de alias")
                return DerivedTable(q, alias)
            t = self.parse_table_ref()
            self.expect("punct", ")")
            return t
        name = self.expect("ident").value
        while self.accept("punct", "."):
            name += "." + self.expect("ident").value
        return TableName(name, self.parse_alias())

    # ── condições ──
    def parse_condition(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.accept_kw("OR"):
            left = BinOp("OR", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self.accept_kw("AND"):
            left = BinOp("AND", left, self.parse_not())
        return left

    def parse_not(self):
        if self.accept_kw("NOT"):
            e = self.parse_not()
            if isinstance(e, Exists):
                return Exists(e.query, not e.negated)
            return UnaryOp("NOT", e)
        return self.parse_predicate()

    def parse_predicate(self):
        if self.accept_kw("EXISTS"):
            self.expect("punct", "(")
            q = self.parse_query()
            self.expect("punct", ")")
            return Exists(q)

        left = self.parse_expr()
        t = self.peek()
        if t.type == "op" and t.value in COMPARISON_OPS:
            op = self.advance().value
            op = "<>" if op == "!=" else op
            return BinOp(op, left, self.parse_expr())

        negated = False
        if self.is_kw("NOT") and self.is_kw("IN", "LIKE", "BETWEEN", k=1):
            self.advance()
            negated = True

        if self.accept_kw("IN"):
            self.expect("punct", "(")
            if self.is_kw("SELECT"):
                q = self.parse_query()
                self.expect("punct", ")")
                return InSubquery(left, q, negated)
            values = self.parse_expr_list()
            self.expect("punct", ")")
            return InList(left, values, negated)
        if self.accept_kw("LIKE"):
            return BinOp("NOT LIKE" if negated else "LIKE", left, self.parse_expr())
        if self.accept_kw("BETWEEN"):
            low = self.parse_expr()
            self.expect_kw("AND")
            high = self.parse_expr()
            return Between(left, low, high, negated)
        if self.accept_kw("IS"):
            neg = bool(self.accept_kw("NOT"))
            self.expect_kw("NULL")
            return IsNull(left, neg)
        return left

    # ── expressões de valor ──
    def parse_expr_list(self):
        items = [self.parse_expr()]
        while self.accept("punct", ","):
            items.append(self.parse_expr())
        return items

    def parse_expr(self):
        left = self.parse_term()
        while self.is_("punct", "+") or self.is_("punct", "-") or self.is_("op", "||"):
            op = self.advance().value
            left = BinOp(op, left, self.parse_term())
        return left

    def parse_term(self):
        left = self.parse_unary()
        while self.is_("punct", "*") or self.is_("punct", "/"):
            op = self.advance().value
            left = BinOp(op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.accept("punct", "-"):
            return UnaryOp("-", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t.type in ("number", "string"):
            self.advance()
            return Literal(t.value)
        if self.is_kw("NULL", "TRUE", "FALSE"):
            return Literal(self.advance().value)
        if self.accept("punct", "("):
            if self.is_kw("SELECT"):
                q = self.parse_query()
                self.expect("punct", ")")
                return SubqueryExpr(q)
            e = self.parse_condition()
            self.expect("punct", ")")
            return e
        if t.type == "ident":
            self.advance()
            name = t.value
            if self.accept("punct", "("):          # chamada de função
                distinct = bool(self.accept_kw("DISTINCT"))
                if self.accept("punct", "*"):
                    args = [Star()]
                elif self.is_("punct", ")"):
                    args = []
                else:
                    args = self.parse_expr_list()
                self.expect("punct", ")")
                return Func(name.upper(), args, distinct)
            if self.accept("punct", "."):          # tabela.coluna ou tabela.*
                if self.accept("punct", "*"):
                    return Star(name)
                return Column(name + "." + self.expect("ident").value)
            return Column(name)
        self.error("Expressão esperada")


# ═══════════════════════════════════════════════════════════════════════
# 4. Formatação (Unicode e LaTeX)
# ═══════════════════════════════════════════════════════════════════════

SYM = {
    "unicode": {
        "pi": "π", "sigma": "σ", "rho": "ρ", "gamma": "γ", "tau": "τ", "delta": "δ",
        "times": "×", "join": "⋈", "left": "⟕", "right": "⟖", "full": "⟗",
        "UNION": "∪", "INTERSECT": "∩", "EXCEPT": "−",
        "AND": "∧", "OR": "∨", "NOT": "¬", "<>": "≠", "<=": "≤", ">=": "≥",
        "arrow": "→", "in": "∈", "notin": "∉", "exists": "∃",
        "desc": "↓", "lbrace": "{", "rbrace": "}",
    },
    "latex": {
        "pi": r"\pi", "sigma": r"\sigma", "rho": r"\rho", "gamma": r"\gamma",
        "tau": r"\tau", "delta": r"\delta",
        "times": r"\times", "join": r"\bowtie",
        # Junções externas: exigem XeLaTeX/LuaLaTeX (símbolos Unicode)
        "left": r"\mathbin{⟕}", "right": r"\mathbin{⟖}", "full": r"\mathbin{⟗}",
        "UNION": r"\cup", "INTERSECT": r"\cap", "EXCEPT": "-",
        "AND": r"\land", "OR": r"\lor", "NOT": r"\lnot ", "<>": r"\neq",
        "<=": r"\leq", ">=": r"\geq",
        "arrow": r"\rightarrow", "in": r"\in", "notin": r"\notin",
        "exists": r"\exists ", "desc": r"\downarrow", "lbrace": r"\{", "rbrace": r"\}",
    },
}

PREC = {"OR": 1, "AND": 2, "=": 4, "<>": 4, "<": 4, ">": 4, "<=": 4, ">=": 4,
        "LIKE": 4, "NOT LIKE": 4, "+": 5, "-": 5, "||": 5, "*": 6, "/": 6}

_TEX_ESC = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
            "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
            "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}


def _tex(s: str) -> str:
    return "".join(_TEX_ESC.get(c, c) for c in s)


def _ident(name: str, style: str) -> str:
    return r"\text{" + _tex(name) + "}" if style == "latex" else name


def _kwtext(text: str, style: str) -> str:
    return r"\text{" + text + "}" if style == "latex" else text


def _prec(e) -> int:
    if isinstance(e, BinOp):
        return PREC[e.op]
    if isinstance(e, UnaryOp) and e.op == "NOT":
        return 3
    if isinstance(e, Between):
        return 3 if e.negated else 2
    if isinstance(e, (InList, InSubquery, IsNull)):
        return 4
    return 10


def fmt(e, style: str = "unicode") -> str:
    """Formata uma expressão SQL em notação de álgebra relacional."""
    S = SYM[style]
    if isinstance(e, Column):
        return _ident(e.name, style)
    if isinstance(e, Literal):
        if style == "latex" and not re.fullmatch(r"\d+(\.\d+)?", e.value):
            return r"\text{" + _tex(e.value) + "}"
        return e.value
    if isinstance(e, Star):
        return f"{_ident(e.table, style)}.*" if e.table else "*"
    if isinstance(e, Func):
        args = ", ".join(fmt(a, style) for a in e.args)
        if e.distinct:
            args = _kwtext("DISTINCT ", style) + args
        return f"{_ident(e.name, style)}({args})"
    if isinstance(e, BinOp):
        p = PREC[e.op]
        left, right = fmt(e.left, style), fmt(e.right, style)
        lp, rp = _prec(e.left), _prec(e.right)
        # ∧ dentro de ∨ ganha parênteses só para facilitar a leitura
        if lp < p or (e.op == "OR" and lp == 2):
            left = f"({left})"
        if rp < p or (rp == p and (e.op in ("-", "/") or p == 4)) or (e.op == "OR" and rp == 2):
            right = f"({right})"
        if e.op in ("LIKE", "NOT LIKE"):
            op = r"\text{ " + e.op + " }" if style == "latex" else e.op
        else:
            op = S.get(e.op, e.op)
        return f"{left} {op} {right}"
    if isinstance(e, UnaryOp):
        inner = fmt(e.operand, style)
        if _prec(e.operand) < 10:
            inner = f"({inner})"
        return (S["NOT"] if e.op == "NOT" else "-") + inner
    if isinstance(e, InList):
        vals = ", ".join(fmt(v, style) for v in e.values)
        sym = S["notin"] if e.negated else S["in"]
        return f"{fmt(e.expr, style)} {sym} {S['lbrace']}{vals}{S['rbrace']}"
    if isinstance(e, InSubquery):
        sym = S["notin"] if e.negated else S["in"]
        return f"{fmt(e.expr, style)} {sym} ({to_ra(e.query).render(style)})"
    if isinstance(e, Between):
        cond = BinOp("AND", BinOp(">=", e.expr, e.low), BinOp("<=", e.expr, e.high))
        s = fmt(cond, style)
        return f"{S['NOT']}({s})" if e.negated else s
    if isinstance(e, IsNull):
        txt = " IS NOT NULL" if e.negated else " IS NULL"
        return fmt(e.expr, style) + (r"\text{" + txt + "}" if style == "latex" else txt)
    if isinstance(e, Exists):
        neg = S["NOT"] if e.negated else ""
        return f"{neg}{S['exists']}({to_ra(e.query).render(style)})"
    if isinstance(e, SubqueryExpr):
        return f"({to_ra(e.query).render(style)})"
    raise TypeError(f"Expressão não suportada: {e!r}")


# ═══════════════════════════════════════════════════════════════════════
# 5. Árvore de Álgebra Relacional
# ═══════════════════════════════════════════════════════════════════════

def _sub(params: str, style: str) -> str:
    if not params:
        return ""
    return f"_{{{params}}}" if style == "latex" else f"[{params}]"


class RANode:
    def children(self):
        return []

    def label(self, style="unicode") -> str:
        raise NotImplementedError

    def render(self, style="unicode") -> str:
        raise NotImplementedError

    def latex(self) -> str:
        return self.render("latex")

    def __str__(self):
        return self.render("unicode")

    def tree(self) -> str:
        """Árvore da consulta em texto (raiz no topo)."""
        lines = []

        def walk(node, prefix, last, root):
            conn = "" if root else ("└── " if last else "├── ")
            lines.append(prefix + conn + node.label())
            new_prefix = prefix if root else prefix + ("    " if last else "│   ")
            kids = node.children()
            for i, c in enumerate(kids):
                walk(c, new_prefix, i == len(kids) - 1, False)

        walk(self, "", True, True)
        return "\n".join(lines)


class Relation(RANode):
    def __init__(self, name):
        self.name = name

    def label(self, style="unicode"):
        return _ident(self.name, style)

    def render(self, style="unicode"):
        return self.label(style)


class UnaryNode(RANode):
    symbol = ""

    def __init__(self, child):
        self.child = child

    def children(self):
        return [self.child]

    def params(self, style) -> str:
        return ""

    def label(self, style="unicode"):
        return SYM[style][self.symbol] + _sub(self.params(style), style)

    def render(self, style="unicode"):
        return f"{self.label(style)}({self.child.render(style)})"


class Selection(UnaryNode):
    symbol = "sigma"

    def __init__(self, condition, child):
        super().__init__(child)
        self.condition = condition

    def params(self, style):
        return fmt(self.condition, style)


def _fmt_item(item: SelectItem, style: str) -> str:
    s = fmt(item.expr, style)
    if item.alias and not (isinstance(item.expr, Column) and item.expr.name == item.alias):
        s += f" {SYM[style]['arrow']} {_ident(item.alias, style)}"
    return s


class Projection(UnaryNode):
    symbol = "pi"

    def __init__(self, items, child):
        super().__init__(child)
        self.items = items

    def params(self, style):
        return ", ".join(_fmt_item(i, style) for i in self.items)


class Rename(UnaryNode):
    symbol = "rho"

    def __init__(self, name, child):
        super().__init__(child)
        self.name = name

    def params(self, style):
        return _ident(self.name, style)


class Distinct(UnaryNode):
    symbol = "delta"


class Grouping(UnaryNode):
    symbol = "gamma"

    def __init__(self, group_by, aggregates, child):
        super().__init__(child)
        self.group_by = group_by
        self.aggregates = aggregates      # lista de (Func, alias | None)

    def params(self, style):
        parts = [fmt(g, style) for g in self.group_by]
        for f, alias in self.aggregates:
            s = fmt(f, style)
            if alias:
                s += f" {SYM[style]['arrow']} {_ident(alias, style)}"
            parts.append(s)
        return ", ".join(parts)


class Sort(UnaryNode):
    symbol = "tau"

    def __init__(self, keys, child):
        super().__init__(child)
        self.keys = keys

    def params(self, style):
        sep = " " if style == "latex" else ""
        return ", ".join(fmt(k.expr, style) + (sep + SYM[style]["desc"] if k.desc else "")
                         for k in self.keys)


class BinaryNode(RANode):
    def __init__(self, left, right):
        self.left, self.right = left, right

    def children(self):
        return [self.left, self.right]

    def op(self, style) -> str:
        raise NotImplementedError

    def label(self, style="unicode"):
        return self.op(style)

    def _associative_with(self, other) -> bool:
        return False

    def render(self, style="unicode"):
        def side(n, is_left):
            s = n.render(style)
            if isinstance(n, BinaryNode) and not (is_left and self._associative_with(n)):
                s = f"({s})"
            return s
        return f"{side(self.left, True)} {self.op(style)} {side(self.right, False)}"


class Product(BinaryNode):
    def op(self, style):
        return SYM[style]["times"]

    def _associative_with(self, other):
        return isinstance(other, Product)


class Join(BinaryNode):
    _KIND = {"INNER": "join", "NATURAL": "join", "LEFT": "left", "RIGHT": "right", "FULL": "full"}

    def __init__(self, kind, condition, using, left, right):
        super().__init__(left, right)
        self.kind, self.condition, self.using = kind, condition, using

    def op(self, style):
        if self.condition is not None:
            params = fmt(self.condition, style)
        elif self.using:
            params = ", ".join(_ident(u, style) for u in self.using)
        else:
            params = ""
        return SYM[style][self._KIND[self.kind]] + _sub(params, style)

    def _associative_with(self, other):
        return self.kind == "NATURAL" and isinstance(other, Join) and other.kind == "NATURAL"


class SetOp(BinaryNode):
    def __init__(self, operation, all_, left, right):
        super().__init__(left, right)
        self.operation, self.all = operation, all_

    def op(self, style):
        return SYM[style][self.operation]

    def _associative_with(self, other):
        return (isinstance(other, SetOp) and other.operation == self.operation
                and self.operation in ("UNION", "INTERSECT"))


# ═══════════════════════════════════════════════════════════════════════
# 6. Conversão SQL → Álgebra Relacional
# ═══════════════════════════════════════════════════════════════════════

AGGREGATES = {"COUNT", "SUM", "AVG", "MIN", "MAX"}


def _is_agg(e) -> bool:
    return isinstance(e, Func) and e.name in AGGREGATES


def _expr_children(e):
    if isinstance(e, BinOp):
        return [e.left, e.right]
    if isinstance(e, UnaryOp):
        return [e.operand]
    if isinstance(e, Func):
        return e.args
    if isinstance(e, InList):
        return [e.expr, *e.values]
    if isinstance(e, (InSubquery, IsNull)):
        return [e.expr]
    if isinstance(e, Between):
        return [e.expr, e.low, e.high]
    return []


def _collect_aggs(e, out):
    if _is_agg(e):
        out.append(e)
        return
    for c in _expr_children(e):
        _collect_aggs(c, out)


def _replace_aggs(e, names):
    """Troca cada agregação pelo nome do atributo gerado em γ."""
    r = lambda x: _replace_aggs(x, names)
    if _is_agg(e):
        return Column(names[fmt(e)])
    if isinstance(e, BinOp):
        return BinOp(e.op, r(e.left), r(e.right))
    if isinstance(e, UnaryOp):
        return UnaryOp(e.op, r(e.operand))
    if isinstance(e, Func):
        return Func(e.name, [r(a) for a in e.args], e.distinct)
    if isinstance(e, InList):
        return InList(r(e.expr), [r(v) for v in e.values], e.negated)
    if isinstance(e, InSubquery):
        return InSubquery(r(e.expr), e.query, e.negated)
    if isinstance(e, Between):
        return Between(r(e.expr), r(e.low), r(e.high), e.negated)
    if isinstance(e, IsNull):
        return IsNull(r(e.expr), e.negated)
    return e


def _convert_from(ref) -> RANode:
    if isinstance(ref, TableName):
        rel = Relation(ref.name)
        return Rename(ref.alias, rel) if ref.alias else rel
    if isinstance(ref, DerivedTable):
        return Rename(ref.alias, to_ra(ref.query))
    if isinstance(ref, JoinClause):
        left, right = _convert_from(ref.left), _convert_from(ref.right)
        if ref.kind == "CROSS":
            return Product(left, right)
        return Join(ref.kind, ref.condition, ref.using, left, right)
    raise TypeError(f"Referência de tabela não suportada: {ref!r}")


def _convert_select(s: Select) -> RANode:
    # FROM
    rel = None
    for ref in s.from_:
        node = _convert_from(ref)
        rel = node if rel is None else Product(rel, node)

    # WHERE
    if s.where is not None:
        rel = Selection(s.where, rel)

    # GROUP BY / agregações
    aggs, names = [], {}

    def register(f, alias=None):
        key = fmt(f)
        if key not in names:
            names[key] = alias or key
            aggs.append((f, alias))

    for item in s.items:                      # agregações com alias primeiro
        if _is_agg(item.expr):
            register(item.expr, item.alias)
    found = []
    for item in s.items:
        _collect_aggs(item.expr, found)
    if s.having is not None:
        _collect_aggs(s.having, found)
    for o in s.order_by:
        _collect_aggs(o.expr, found)
    for f in found:
        register(f)

    items, having, order = s.items, s.having, s.order_by
    if s.group_by or aggs:
        rel = Grouping(s.group_by, aggs, rel)
        items = [SelectItem(_replace_aggs(i.expr, names), i.alias) for i in items]
        having = _replace_aggs(having, names) if having is not None else None
        order = [OrderItem(_replace_aggs(o.expr, names), o.desc) for o in order]

    # HAVING
    if having is not None:
        rel = Selection(having, rel)

    # SELECT
    select_all = len(items) == 1 and isinstance(items[0].expr, Star) and items[0].expr.table is None
    if not select_all:
        rel = Projection(items, rel)

    # DISTINCT
    if s.distinct:
        rel = Distinct(rel)

    # ORDER BY
    if order:
        rel = Sort(order, rel)
    return rel


def to_ra(query) -> RANode:
    """Converte a AST de uma consulta SQL em uma árvore de álgebra relacional."""
    if isinstance(query, SetOperation):
        return SetOp(query.op, query.all, to_ra(query.left), to_ra(query.right))
    return _convert_select(query)


# ═══════════════════════════════════════════════════════════════════════
# 7. API pública
# ═══════════════════════════════════════════════════════════════════════

def parse_sql(sql: str):
    """Retorna a AST da consulta SQL."""
    return Parser(sql).parse()


def sql_to_ra_tree(sql: str) -> RANode:
    """Retorna o nó raiz da expressão de álgebra relacional."""
    return to_ra(parse_sql(sql))


def sql_to_ra(sql: str, style: str = "unicode") -> str:
    """Converte SQL em álgebra relacional (style='unicode' ou 'latex')."""
    return sql_to_ra_tree(sql).render(style)


def sql_to_latex(sql: str) -> str:
    return sql_to_ra(sql, "latex")


def sql_to_tree(sql: str) -> str:
    """Árvore da consulta em texto."""
    return sql_to_ra_tree(sql).tree()


# ═══════════════════════════════════════════════════════════════════════
# 8. Linha de comando
# ═══════════════════════════════════════════════════════════════════════

EXEMPLOS = [
    "SELECT * FROM aluno",
    "SELECT nome, idade FROM aluno WHERE idade > 18 AND curso = 'CC'",
    "SELECT DISTINCT a.nome FROM aluno a, matricula m WHERE a.id = m.aluno_id",
    "SELECT a.nome, d.titulo FROM aluno a JOIN matricula m ON a.id = m.aluno_id "
    "JOIN disciplina d ON m.disc_id = d.id WHERE d.creditos >= 4",
    "SELECT nome FROM aluno NATURAL JOIN matricula",
    "SELECT p.nome, d.titulo FROM professor p LEFT JOIN disciplina d ON p.id = d.prof_id",
    "SELECT curso, COUNT(*) AS total, AVG(idade) FROM aluno GROUP BY curso "
    "HAVING COUNT(*) > 10 ORDER BY total DESC",
    "SELECT nome FROM aluno WHERE idade BETWEEN 18 AND 25 OR curso IN ('CC', 'SI')",
    "SELECT nome FROM aluno WHERE id NOT IN (SELECT aluno_id FROM matricula)",
    "SELECT nome FROM professor UNION SELECT nome FROM aluno",
    "SELECT t.curso FROM (SELECT curso, idade FROM aluno WHERE idade > 30) AS t",
    "SELECT nome, salario * 1.1 AS novo_salario FROM funcionario WHERE NOT (dept = 5 OR salario < 1000)",
]


def _show(sql, latex=False, arvore=False):
    node = sql_to_ra_tree(sql)
    print(node.render("latex" if latex else "unicode"))
    if arvore:
        print()
        print(node.tree())


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Converte SQL em Álgebra Relacional.")
    ap.add_argument("sql", nargs="?", help="consulta SQL (entre aspas)")
    ap.add_argument("--latex", action="store_true", help="saída em LaTeX")
    ap.add_argument("--arvore", action="store_true", help="mostra a árvore da consulta")
    ap.add_argument("--exemplos", action="store_true", help="roda os exemplos embutidos")
    args = ap.parse_args(argv)

    try:
        if args.exemplos:
            for sql in EXEMPLOS:
                print("SQL:", sql)
                print("AR: ", end="")
                _show(sql, args.latex, args.arvore)
                print("-" * 70)
        elif args.sql:
            _show(args.sql, args.latex, args.arvore)
        else:
            print("Digite uma consulta SQL terminada em ';' (linha vazia para sair).")
            buf = []
            while True:
                try:
                    line = input("sql> " if not buf else "...> ")
                except EOFError:
                    break
                if not line.strip() and not buf:
                    break
                buf.append(line)
                if line.rstrip().endswith(";"):
                    try:
                        _show(" ".join(buf), args.latex, args.arvore)
                    except SQLSyntaxError as e:
                        print("Erro:", e)
                    buf = []
    except SQLSyntaxError as e:
        print("Erro:", e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())