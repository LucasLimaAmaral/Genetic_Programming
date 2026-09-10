"""
Integra a Programação Genética (GP) de geração de queries com a validação
de resultado usada em exportar_query_para_csv.py / compara_query_csv.py.

Ideia: para cada indivíduo gerado pelo GP, a query resultante é executada
de verdade no PostgreSQL e comparada LINHA A LINHA com um CSV de referência
(a "query alvo" que você já exportou antes com exportar_query_para_csv.py).

Fitness:
    - Critério PRINCIPAL: quantidade de linhas que divergem do CSV de
      referência (0 = resultado idêntico).
    - Critério SECUNDÁRIO (desempate): tempo real de execução da query,
      medido na própria chamada — já que a query precisa rodar por completo
      para dar pra comparar. Isso é conveniente porque é exatamente a
      métrica que o TCC quer estudar (tempo de execução), sem precisar de
      uma chamada extra de EXPLAIN.

Os dois critérios são combinados num único número (diferenca * peso + tempo)
de forma que qualquer melhora de corretude sempre pesa mais que qualquer
diferença de tempo — funciona como uma ordenação lexicográfica.

LIMITAÇÃO CONHECIDA: como a query gerada é sempre "SELECT * FROM (joins)",
se duas tabelas do join tiverem colunas com o mesmo nome (ex.: user_id
aparecendo em orders e em users), o Postgres retorna colunas duplicadas e o
pandas renomeia a segunda ocorrência (ex.: "user_id.1"). Isso é tratado de
forma best-effort comparando o "multiset" de nomes-base de coluna, mas o
pareamento de VALORES entre colunas duplicadas não é garantido se a ordem
dos joins for diferente entre o indivíduo e a referência. Se isso virar um
problema real na prática, a solução correta é reescrever sql_select para
gerar aliases explícitos (tabela.coluna AS tabela_coluna) em vez de "*".

Requisitos:
    pip install deap numpy pandas psycopg2-binary
"""

import re
import time
import random
import numpy as np
import pandas as pd
import psycopg2
from deap import base, creator, tools, gp

# Reaproveita pset, tabelas, relações e as primitivas de join já corrigidas
from gp_sql_query_optimizer import (
    pset, Tabela, QueryFinal, TABELAS, RELACOES_VALIDAS,
)

# ---------------------------------------------------------------------------
# CONFIGURAÇÃO
# ---------------------------------------------------------------------------
DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "dbname": "Ecomerce",
    "user": "postgres",
    "password": "admin",
}

# CSV de referência — o resultado que o GP deve tentar reproduzir.
# Gere com exportar_query_para_csv.py, usando como QUERY a consulta "alvo".
CAMINHO_CSV_REFERENCIA = "D:/Genetic_Programming/saidas/query_result.csv"

# Onde salvar o resultado do melhor indivíduo encontrado, no fim da execução
CAMINHO_CSV_MELHOR_INDIVIDUO = "D:/Genetic_Programming/saidas/melhor_individuo.csv"

# Penalidades / pesos do fitness
PENALIDADE_JOIN_INVALIDO = 10 ** 12   # árvore montou join sem relação válida
PENALIDADE_ERRO_EXECUCAO = 10 ** 11   # Postgres rejeitou a query em si
PESO_DIFERENCA_LINHAS = 10 ** 6       # cada linha divergente pesa MUITO mais que tempo


# ---------------------------------------------------------------------------
# CARREGA O CSV DE REFERÊNCIA UMA ÚNICA VEZ
# ---------------------------------------------------------------------------
_df_referencia = pd.read_csv(CAMINHO_CSV_REFERENCIA)


def _nomes_base(colunas):
    """Remove sufixos que o pandas adiciona a colunas duplicadas
    (ex.: 'user_id.1' -> 'user_id'), pra comparar o multiset de nomes."""
    return sorted(re.sub(r"\.\d+$", "", c) for c in colunas)


_colunas_base_referencia = _nomes_base(_df_referencia.columns)


def _normalizar(df: pd.DataFrame) -> pd.DataFrame:
    """Mesma normalização de compara_query_csv.py: converte tudo pra string
    e ordena as linhas pelo conteúdo (não há coluna chave, então a ordem
    original das linhas não importa pra comparação)."""
    colunas = list(df.columns)
    return df.astype(str).sort_values(by=colunas).reset_index(drop=True)


def calcular_diferenca(df_query: pd.DataFrame) -> int:
    """
    Quantas linhas divergem entre o resultado da query do indivíduo e o CSV
    de referência. 0 = resultado idêntico (mesmas tabelas, mesmos dados).

    Se o conjunto de colunas não bater (ou seja, o indivíduo juntou um
    conjunto de tabelas diferente do alvo), retorna uma penalidade alta —
    nesse caso nem faz sentido comparar célula a célula.
    """
    if _nomes_base(df_query.columns) != _colunas_base_referencia:
        return 1_000_000

    try:
        df_query_norm = _normalizar(df_query)
        df_ref_norm = _normalizar(_df_referencia)
    except KeyError:
        # Colunas duplicadas em ordens diferentes impedem o alinhamento —
        # ver limitação conhecida no topo do arquivo.
        return 1_000_000

    if len(df_query_norm) != len(df_ref_norm):
        linhas_query = set(map(tuple, df_query_norm.values))
        linhas_ref = set(map(tuple, df_ref_norm.values))
        return len(linhas_query.symmetric_difference(linhas_ref))

    if df_query_norm.equals(df_ref_norm):
        return 0

    return int((df_query_norm.values != df_ref_norm.values).any(axis=1).sum())


# ---------------------------------------------------------------------------
# CONEXÃO COM O POSTGRES
# ---------------------------------------------------------------------------
_conn = psycopg2.connect(**DB_CONFIG)
_conn.autocommit = True


def executar_query(query_string: str):
    """Roda a query de verdade e mede o tempo de execução (usado como
    critério secundário de fitness)."""
    inicio = time.perf_counter()
    df = pd.read_sql_query(query_string, _conn)
    tempo = time.perf_counter() - inicio
    return df, tempo


# ---------------------------------------------------------------------------
# DEAP: toolbox próprio (reaproveitando o pset importado)
# ---------------------------------------------------------------------------
toolbox = base.Toolbox()
toolbox.register("expr", gp.genHalfAndHalf, pset=pset, min_=1, max_=4)
toolbox.register("individual", tools.initIterate, creator.Individual, toolbox.expr)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)
toolbox.register("compile", gp.compile, pset=pset)


def evaluate_query(individual):
    try:
        query_string = toolbox.compile(expr=individual)
    except Exception:
        return (PENALIDADE_JOIN_INVALIDO,)

    if query_string == "ERROR_INVALID_JOIN":
        return (PENALIDADE_JOIN_INVALIDO,)

    try:
        df_query, tempo_execucao = executar_query(query_string)
    except Exception:
        # Sintaticamente válida pra nós, mas o Postgres rejeitou (ex.: erro
        # de tipo, timeout). Penaliza sem travar a evolução.
        return (PENALIDADE_ERRO_EXECUCAO,)

    diferenca_linhas = calcular_diferenca(df_query)

    fitness = diferenca_linhas * PESO_DIFERENCA_LINHAS + tempo_execucao
    return (fitness,)


toolbox.register("evaluate", evaluate_query)
toolbox.register("select", tools.selTournament, tournsize=5)
toolbox.register("mate", gp.cxOnePoint)
toolbox.register("mutate", gp.mutUniform, expr=toolbox.expr, pset=pset)

toolbox.decorate("mate", gp.staticLimit(key=lambda ind: ind.height, max_value=7))
toolbox.decorate("mutate", gp.staticLimit(key=lambda ind: ind.height, max_value=7))


def exportar_para_csv(df: pd.DataFrame, caminho: str) -> None:
    df.to_csv(caminho, index=False)
    print(f"Resultado do melhor indivíduo salvo em '{caminho}' ({len(df)} linhas).")


def relatorio_final(individual):
    """Reproduz o mesmo relatório de compara_query_csv.py para o melhor
    indivíduo encontrado: diz se bateu exatamente e, se não, mostra as
    diferenças."""
    query_string = toolbox.compile(expr=individual)
    print("\n" + "=" * 60)
    print("MELHOR QUERY ENCONTRADA:")
    print("=" * 60)
    print(query_string)

    if query_string == "ERROR_INVALID_JOIN":
        print("\n⚠️ O melhor indivíduo encontrado é uma árvore inválida — "
              "aumente o número de gerações/população ou revise as relações.")
        return

    df_query, tempo = executar_query(query_string)
    diferenca = calcular_diferenca(df_query)

    print(f"\nTempo de execução: {tempo:.4f}s")
    print(f"Linhas divergentes em relação ao CSV de referência: {diferenca}")

    if diferenca == 0:
        print("\n✅ O GP encontrou uma query com resultado IDÊNTICO ao alvo!")
    else:
        print("\n⚠️ O GP não chegou num resultado idêntico ao alvo. "
              "Considere mais gerações, população maior, ou verificar se o "
              "conjunto de tabelas do CSV de referência é alcançável pelas "
              "relações em RELACOES_VALIDAS.")

    exportar_para_csv(df_query, CAMINHO_CSV_MELHOR_INDIVIDUO)


def main():
    random.seed(42)

    pop = toolbox.population(n=50)
    hof = tools.HallOfFame(1)

    stats = tools.Statistics(lambda ind: ind.fitness.values)
    stats.register("avg", np.mean)
    stats.register("std", np.std)
    stats.register("min", np.min)
    stats.register("max", np.max)

    print("Iniciando a evolução das queries SQL (validando contra CSV de referência)...\n")

    # eaSimple importado localmente pra manter esse arquivo independente
    from deap import algorithms
    pop, logbook = algorithms.eaSimple(pop, toolbox, cxpb=0.6, mutpb=0.2, ngen=20,
                                        stats=stats, halloffame=hof, verbose=True)

    print("\nEvolução finalizada!")
    relatorio_final(hof[0])

    return pop, logbook, hof


if __name__ == "__main__":
    main()
