import operator
import random
import numpy as np
import pandas as pd
import warnings
from deap import algorithms, base, creator, tools, gp

warnings.filterwarnings('ignore', category=UserWarning)

# =============================================================================
# 1. CONFIGURAÇÕES E CONSTANTES GERAIS
# =============================================================================
CAMINHO_CSV = "D:/Genetic_Programming/saidas/query_result.csv"
USE_REAL_DB = True

DB_CONFIG = dict(
    host="localhost",
    port=5432,
    dbname="Ecomerce",
    user="postgres",
    password="admin",
)

# Hiperparâmetros do Algoritmo Genético
GERACOES = 5
POPULACAO_INICIAL = 100
ALTURA_MAXIMA_ARVORE = 3 # Ajustado para suportar apenas as tabelas ativas sem repetir
_cache_fitness = {}
PENALIDADE_INVALIDA = float('inf')
# Objetivo SQL
COLUNAS_ALVO = "orders.order_id, orders.status, orders.total_amount, orders.created_at"

TABELAS = [
    # "addresses", 
    # "audit_log", 
    # "categories", 
    # "coupons", 
    # "order_coupons", 
    # "order_items", 
    "orders", 
    # "payments",
    # "product_suppliers", 
    # "product_variants", 
    # "products", 
    # "reviews", 
    # "shipments", 
    # "suppliers",
    # "user_profiles", 
    "users", 
    # "wishlist_items", 
    # "wishlists"
]

RELACOES_VALIDAS = {
    frozenset(["addresses", "users"]): "addresses.user_id = users.user_id",
    frozenset(["audit_log", "users"]): "audit_log.user_id = users.user_id",
    frozenset(["categories"]): "categories.parent_id = categories.category_id",
    frozenset(["order_coupons", "coupons"]): "order_coupons.coupon_id = coupons.coupon_id",
    frozenset(["order_coupons", "orders"]): "order_coupons.order_id = orders.order_id",
    frozenset(["order_items", "orders"]): "order_items.order_id = orders.order_id",
    frozenset(["order_items", "product_variants"]): "order_items.variant_id = product_variants.variant_id",
    frozenset(["orders", "addresses"]): "orders.address_id = addresses.address_id",
    frozenset(["orders", "users"]): "orders.user_id = users.user_id",
    frozenset(["payments", "orders"]): "payments.order_id = orders.order_id",
    frozenset(["product_suppliers", "products"]): "product_suppliers.product_id = products.product_id",
    frozenset(["product_suppliers", "suppliers"]): "product_suppliers.supplier_id = suppliers.supplier_id",
    frozenset(["product_variants", "products"]): "product_variants.product_id = products.product_id",
    frozenset(["products", "categories"]): "products.category_id = categories.category_id",
    frozenset(["reviews", "products"]): "reviews.product_id = products.product_id",
    frozenset(["reviews", "users"]): "reviews.user_id = users.user_id",
    frozenset(["shipments", "orders"]): "shipments.order_id = orders.order_id",
    frozenset(["user_profiles", "users"]): "user_profiles.user_id = users.user_id",
    frozenset(["wishlist_items", "products"]): "wishlist_items.product_id = products.product_id",
    frozenset(["wishlist_items", "wishlists"]): "wishlist_items.wishlist_id = wishlists.wishlist_id",
    frozenset(["wishlists", "users"]): "wishlists.user_id = users.user_id",
}


# =============================================================================
# 2. INICIALIZAÇÃO DE DADOS E CONEXÃO (ESTADO GLOBAL)
# =============================================================================
# 2.1 Carregamento do CSV Alvo
try:
    df_alvo = pd.read_csv(CAMINHO_CSV)
except Exception as e:
    print(f"Erro ao carregar o CSV alvo: {e}")
    df_alvo = pd.DataFrame()

# 2.2 Conexão com o PostgreSQL
_conn = None
if USE_REAL_DB:
    try:
        import psycopg2
        _conn = psycopg2.connect(**DB_CONFIG)
        _conn.autocommit = True
    except Exception as e:
        print(f"[AVISO] Não foi possível conectar ao Postgres ({e}). Simulando custo.")
        USE_REAL_DB = False


# =============================================================================
# 3. PRIMITIVAS DA ÁRVORE GENÉTICA (LÓGICA SQL)
# =============================================================================
class Tabela: pass
class QueryFinal: pass

def _buscar_condicao(tabelas_esq, tabelas_dir):
    for t1 in tabelas_esq:
        for t2 in tabelas_dir:
            chave = frozenset([t1, t2])
            if chave in RELACOES_VALIDAS:
                return RELACOES_VALIDAS[chave]
    return None

def sql_inner(esq, dir_):
    str_esq, tabelas_esq = esq
    str_dir, tabelas_dir = dir_

    if not tabelas_esq or not tabelas_dir or not tabelas_esq.isdisjoint(tabelas_dir):
        return ("ERROR_INVALID_JOIN", frozenset())

    condicao = _buscar_condicao(tabelas_esq, tabelas_dir)
    if condicao is None:
        return ("ERROR_INVALID_JOIN", frozenset())

    return (f"({str_esq} INNER JOIN {str_dir} ON {condicao})", tabelas_esq | tabelas_dir)

def sql_left(esq, dir_):
    str_esq, tabelas_esq = esq
    str_dir, tabelas_dir = dir_

    if not tabelas_esq or not tabelas_dir or not tabelas_esq.isdisjoint(tabelas_dir):
        return ("ERROR_INVALID_JOIN", frozenset())

    condicao = _buscar_condicao(tabelas_esq, tabelas_dir)
    if condicao is None:
        return ("ERROR_INVALID_JOIN", frozenset())

    return (f"({str_esq} LEFT JOIN {str_dir} ON {condicao})", tabelas_esq | tabelas_dir)

def sql_select(tabela):
    str_tab, tabelas = tabela
    if not tabelas or str_tab == "ERROR_INVALID_JOIN":
        return "ERROR_INVALID_JOIN"
    return f"(SELECT {COLUNAS_ALVO} FROM {str_tab})"


# =============================================================================
# 4. FUNÇÕES DE AVALIAÇÃO (FITNESS)
# =============================================================================
def evaluate_query(individual):
    query_string = toolbox.compile(expr=individual)
    if query_string in _cache_fitness:
        return _cache_fitness[query_string]
    resultado = avaliacao(query_string)  # sua lógica atual
    _cache_fitness[query_string] = resultado
    return resultado

def custo_real_via_explain(query_limpa):
    with _conn.cursor() as cur:
        cur.execute(f"EXPLAIN (FORMAT JSON) {query_limpa}")
        plano = cur.fetchone()[0]
        return plano[0]["Plan"]["Total Cost"]

def calcular_penalidade_dados(df_banco: pd.DataFrame, df_csv: pd.DataFrame) -> float:
    penalidade = 0.0
    colunas_banco, colunas_csv = set(df_banco.columns), set(df_csv.columns)

    so_banco, so_csv = colunas_banco - colunas_csv, colunas_csv - colunas_banco
    penalidade += (len(so_banco) + len(so_csv)) * 10000.0

    colunas_comuns = list(colunas_banco.intersection(colunas_csv))
    if not colunas_comuns:
        return penalidade + 50000.0

    df_banco = df_banco[colunas_comuns].copy()
    df_csv_comparacao = df_csv[colunas_comuns].copy()

    for col in colunas_comuns:
        if pd.api.types.is_numeric_dtype(df_banco[col]):
            df_banco[col] = df_banco[col].round(2)
            df_csv_comparacao[col] = df_csv_comparacao[col].round(2)
        elif "date" in col or "created_at" in col or "_at" in col:
            df_banco[col] = pd.to_datetime(df_banco[col])
            df_csv_comparacao[col] = pd.to_datetime(df_csv_comparacao[col])

    penalidade += abs(len(df_banco) - len(df_csv_comparacao)) * 500.0

    df_banco_str = df_banco.astype(str).sort_values(by=colunas_comuns).reset_index(drop=True)
    df_csv_str = df_csv_comparacao.astype(str).sort_values(by=colunas_comuns).reset_index(drop=True)

    if not df_banco_str.equals(df_csv_str):
        min_len = min(len(df_banco_str), len(df_csv_str))
        if min_len > 0:
            diferencas = df_banco_str.iloc[:min_len].compare(df_csv_str.iloc[:min_len])
            penalidade += len(diferencas) * 100.0

    return penalidade

def avaliacao(query_string):
    try:

        if query_string == "ERROR_INVALID_JOIN" or not USE_REAL_DB or _conn is None:
            return (PENALIDADE_INVALIDA,)

        query_limpa = query_string[1:-1] if query_string.startswith("(") else query_string
        
        try:
            custo_performance = custo_real_via_explain(query_limpa)
            df_banco = pd.read_sql_query(query_limpa, _conn)
        except Exception as e:
            if _conn is not None:
                _conn.rollback()
            print(f"[ERRO INESPERADO] {query_string} \n{type(e).__name__}: {e}")
            return (PENALIDADE_INVALIDA,)

        penalidade_dados = calcular_penalidade_dados(df_banco, df_alvo)
        fitness_final = penalidade_dados + (custo_performance / 1000000.0)

        return (fitness_final,)
    except Exception:
        if _conn is not None:
             _conn.rollback()
        return (PENALIDADE_INVALIDA,)


# =============================================================================
# 5. CONFIGURAÇÃO DO DEAP (TOOLBOX E SETUP)
# =============================================================================
pset = gp.PrimitiveSetTyped("MAIN", [], QueryFinal)

for a in TABELAS:
    pset.addTerminal((a, frozenset([a])), Tabela, name=a)

pset.addPrimitive(sql_inner, [Tabela, Tabela], Tabela)
pset.addPrimitive(sql_left,  [Tabela, Tabela], Tabela)
pset.addPrimitive(sql_select, [Tabela], QueryFinal)

creator.create("FitnessMin", base.Fitness, weights=(-1.0,))
creator.create("Individual", gp.PrimitiveTree, fitness=creator.FitnessMin)

toolbox = base.Toolbox()
toolbox.register("expr", gp.genHalfAndHalf, pset=pset, min_=1, max_=ALTURA_MAXIMA_ARVORE)
toolbox.register("individual", tools.initIterate, creator.Individual, toolbox.expr)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)
toolbox.register("compile", gp.compile, pset=pset)
toolbox.register("evaluate", evaluate_query)
toolbox.register("select", tools.selTournament, tournsize=2)
toolbox.register("mate", gp.cxOnePoint)
toolbox.register("mutate", gp.mutUniform, expr=toolbox.expr, pset=pset)

toolbox.decorate("mate", gp.staticLimit(key=operator.attrgetter("height"), max_value=ALTURA_MAXIMA_ARVORE))
toolbox.decorate("mutate", gp.staticLimit(key=operator.attrgetter("height"), max_value=ALTURA_MAXIMA_ARVORE))


# =============================================================================
# 6. EXECUÇÃO PRINCIPAL
# =============================================================================
def main():
    random.seed(42)

    pop = toolbox.population(n=POPULACAO_INICIAL)
    hof = tools.HallOfFame(1)

    stats = tools.Statistics(lambda ind: ind.fitness.values)
    stats.register("avg", np.mean)
    stats.register("std", np.std)
    stats.register("min", np.min)
    stats.register("max", np.max)

    print(f"Iniciando evolução com {POPULACAO_INICIAL} indivíduos por {GERACOES} gerações...\n")

    pop, logbook = algorithms.eaSimple(
        pop, toolbox, cxpb=0.6, mutpb=0.2, ngen=GERACOES,
        stats=stats, halloffame=hof, verbose=True
    )

    print("\nEvolução finalizada!")

    melhor_individuo = hof[0]
    melhor_query_string = toolbox.compile(expr=melhor_individuo)

    print("\n" + "=" * 50)
    print("MELHOR QUERY ENCONTRADA:")
    print("=" * 50)
    print(melhor_query_string)

    return pop, logbook, hof

if __name__ == "__main__":
    main()