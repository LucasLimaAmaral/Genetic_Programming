# -*- coding: utf-8 -*-
"""
sistema.py — carrega o sistema que está sendo testado (sql2ra.py + otimizador_ra.py)
a partir da pasta indicada em --sistema (padrão: ./sistema) e confere se ele tem tudo
o que o kit usa.

O kit não reimplementa nada do otimizador: ele só CHAMA as funções do seu código
(conversão, regras, modelo de custo, verificação por execução e o algoritmo genético)
e mede o que elas devolvem. Por isso, antes de começar, a lista abaixo é conferida:
se você renomeou alguma função na versão nova, o kit avisa logo no início qual falta,
em vez de quebrar no meio da bateria.
"""
from __future__ import annotations

import importlib
import os
import sys

from .comum import sha256

# O que o kit usa de cada módulo, e para quê (aparece no log se faltar algo).
API_SQL2RA = {
    "sql_to_ra_tree": "converter SQL em árvore de álgebra relacional (objetivo 1)",
    "fmt": "escrever condições em notação de álgebra",
    "Relation": "nós da árvore", "Rename": "nós da árvore", "Selection": "nós da árvore",
    "Projection": "nós da árvore", "Product": "nós da árvore", "Join": "nós da árvore",
    "Grouping": "nós da árvore", "Distinct": "nós da árvore", "Sort": "nós da árvore",
    "BinOp": "expressões (usado na geração de mutantes)", "Literal": "expressões",
    "Column": "expressões",
}
API_OTIMIZADOR = {
    "Catalogo": "catálogo de estatísticas (objetivo 3)",
    "otimizar": "programação genética com DEAP (objetivos 2, 5 e 6)",
    "custo": "função de aptidão / modelo de custo (objetivo 3)",
    "estimar": "estimativa de tuplas e custo por nó (objetivo 3)",
    "esquema": "atributos de saída de cada nó",
    "blocos": "conversão de tuplas em blocos",
    "seletividade": "seletividade de predicados",
    "candidatos": "reescritas possíveis por regra de equivalência (objetivo 2)",
    "aplicar_passo": "aplicar uma regra aleatória (busca aleatória)",
    "substituir": "trocar uma subárvore", "valido": "checar referências de atributos",
    "testar_regras": "teste isolado das regras por execução (objetivo 2/4)",
    "verificar_equivalencia": "execução em bancos aleatórios (objetivo 4)",
    "avaliar_ra": "executar uma expressão num banco em memória (objetivo 4)",
    "banco_aleatorio": "gerar bancos aleatórios (objetivo 4)",
    "perfil_consulta": "gerador dirigido pela consulta (objetivo 4)",
    "_literais_da_arvore": "literais usados pelo gerador de bancos",
    "_normaliza": "comparar resultados como multiconjuntos",
    "_marca_folhas": "identificar folhas (usado no cruzamento)",
    "nos": "percorrer a árvore", "filhos": "percorrer a árvore", "eh_folha": "percorrer a árvore",
    "tamanho": "nº de nós (2º critério da aptidão)", "conjuncoes": "separar condições ∧",
    "e_logico": "juntar condições ∧", "refs_rasas": "atributos citados numa condição",
    "casar": "resolver referências de atributos", "novo_no": "copiar nós",
    "REGRAS": "lista de regras de equivalência (objetivo 2)",
}


class Sistema:
    def __init__(self, pasta, registro):
        self.pasta = os.path.abspath(pasta)
        self.reg = registro
        for arq in ("sql2ra.py", "otimizador_ra.py"):
            if not os.path.exists(os.path.join(self.pasta, arq)):
                raise SystemExit(f"Não encontrei {arq} em {self.pasta}.\n"
                                 f"Copie o seu sql2ra.py e o seu otimizador_ra.py para essa pasta "
                                 f"ou indique outra com --sistema.")
        sys.path.insert(0, self.pasta)
        self.S = importlib.import_module("sql2ra")
        # O sql2ra.py tem um print(tokens) de depuração em tokenize(); silencia só ele.
        if hasattr(self.S, "tokenize"):
            self.S.tokenize.__globals__["print"] = lambda *a, **k: None
        self.O = importlib.import_module("otimizador_ra")
        self.hash = {arq: sha256(os.path.join(self.pasta, arq)) for arq in ("sql2ra.py", "otimizador_ra.py")}
        self._conferir_api()

    def _conferir_api(self):
        faltam = [(m, nome, uso) for m, api in (("sql2ra", API_SQL2RA), ("otimizador_ra", API_OTIMIZADOR))
                  for nome, uso in api.items()
                  if not hasattr(self.S if m == "sql2ra" else self.O, nome)]
        if faltam:
            for m, nome, uso in faltam:
                self.reg.erro(f"{m}.{nome} não existe (o kit usa para: {uso})")
            raise SystemExit("A versão do sistema na pasta não tem funções que o kit usa (lista acima). "
                             "Ajuste os nomes no kit (kit/sistema.py) ou no seu código.")
        self.reg.ok(f"sistema carregado de {self.pasta}")
        for arq, h in self.hash.items():
            self.reg.resultado(f"{arq}: SHA-256 {h[:16]}… (identifica exatamente a versão testada)")
        self.reg.resultado(f"{len(self.O.REGRAS)} funções de regras de equivalência encontradas: "
                           + ", ".join(r.__name__ for r in self.O.REGRAS))

    # -- atalhos usados pelas etapas ---------------------------------------------------
    def arvore(self, sql):
        """SQL → árvore de álgebra relacional (com as folhas numeradas, como o otimizador faz)."""
        raiz = self.S.sql_to_ra_tree(sql)
        self.O._marca_folhas(raiz)
        return raiz
