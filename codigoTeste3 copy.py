import operator
import math
import random
import numpy as np
from deap import algorithms, base, creator, tools, gp
import pandas as pd
import warnings

# Ignorar warnings do pandas para execuções de queries via string direta
warnings.filterwarnings('ignore', category=UserWarning)

# Carregue o CSV uma única vez (usando o caminho referenciado no seu script)
CAMINHO_CSV = "D:/Genetic_Programming/saidas/query_result.csv"
try:
    df_alvo = pd.read_csv(CAMINHO_CSV)
except Exception as e:
    print(f"Erro ao carregar o CSV alvo: {e}")
    df_alvo = pd.DataFrame()

# ---------------------------------------------------------------------------
# CONFIGURAÇÃO DE CONEXÃO COM O POSTGRES (para custo real via EXPLAIN)
# ---------------------------------------------------------------------------
# Se USE_REAL_DB = True, o script tenta conectar via psycopg2 e usar
# EXPLAIN (FORMAT JSON) para pegar o "Total Cost" estimado pelo planner.
# Se a conexão falhar ou USE_REAL_DB = False, cai de volta na simulação
# (deixada só como placeholder para não travar o desenvolvimento).
USE_REAL_DB = True

DB_CONFIG = dict(
    host="localhost",
    port=5432,
    dbname="Ecomerce",
    user="postgres",
    password="admin",
)

_conn = None
if USE_REAL_DB:
    try:
        import psycopg2
        _conn = psycopg2.connect(**DB_CONFIG)
        _conn.autocommit = True
    except Exception as e:
        print(f"[AVISO] Não foi possível conectar ao Postgres ({e}). "
              f"Caindo de volta para a simulação de custo.")
        USE_REAL_DB = False


# ---------------------------------------------------------------------------
# TABELAS E RELAÇÕES
#
# CORREÇÃO: os nomes em TABELAS agora usam exatamente a mesma grafia que
# aparece nas condições de RELACOES_VALIDAS (antes havia divergência em
# products_variants/product_variants, products_suppliers/product_suppliers,
# users_profiles/user_profiles e wishlist/wishlists — o que fazia qualquer
# join envolvendo essas tabelas cair sempre em ERROR_INVALID_JOIN).
# ---------------------------------------------------------------------------
TABELAS = [
    #"addresses", 
    #"audit_log", 
    #"categories", 
    #"coupons", 
    #"order_coupons", 
    #"order_items", 
    "orders", 
    #"payments",
    #"product_suppliers", 
    #"product_variants", 
    #"products", 
    #"reviews", 
    #"shipments", 
    #"suppliers",
    #"user_profiles", 
    "users", 
    #"wishlist_items", 
    #"wishlists"
    ]

RELACOES_VALIDAS = {
    frozenset(["addresses", "users"]): "addresses.user_id = users.user_id",
    frozenset(["audit_log", "users"]): "audit_log.user_id = users.user_id",

    # Auto-relacionamento da tabela categories (hierarquia parent/child).
    # OBS/limitação conhecida: com o modelo atual de árvore (um terminal por
    # tabela, sem alias), não é possível montar "categories c1 JOIN categories
    # c2" — precisaria de um mecanismo de aliasing para isso funcionar de
    # verdade. Deixado aqui apenas documentado; não é usado na prática ainda.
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

COLUNAS_ALVO = "orders.order_id, orders.status, orders.total_amount, orders.created_at"
GERACOES = 5
POPULACAO_INICIAL = 100
# Classes vazias usadas apenas para tipagem no DEAP
class Tabela: pass
class QueryFinal: pass

pset = gp.PrimitiveSetTyped("MAIN", [], QueryFinal)


# ---------------------------------------------------------------------------
# CORREÇÃO ESTRUTURAL PRINCIPAL
#
# Antes: sql_inner/sql_left recebiam a STRING SQL já montada do sub-nó e
# tentavam achar essa string composta como chave em RELACOES_VALIDAS — o que
# nunca batia para árvores com 3+ tabelas (só join de 2 tabelas funcionava).
#
# Agora: cada nó do tipo Tabela carrega uma tupla (sql_string, tabelas_incluidas),
# onde tabelas_incluidas é o frozenset de todas as tabelas já unidas até ali.
# Para decidir se um novo join é válido, procuramos uma relação conhecida
# entre QUALQUER tabela do lado esquerdo e QUALQUER tabela do lado direito —
# não mais uma comparação direta da string composta.
# ---------------------------------------------------------------------------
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

    # Erro já propagado de um sub-nó: não adianta continuar procurando.
    if not tabelas_esq or not tabelas_dir:
        return ("ERROR_INVALID_JOIN", frozenset())

    # =========================================================
    # NOVA REGRA: Impede tabelas duplicadas na mesma query
    # =========================================================
    if not tabelas_esq.isdisjoint(tabelas_dir):
        return ("ERROR_INVALID_JOIN", frozenset())

    condicao = _buscar_condicao(tabelas_esq, tabelas_dir)
    if condicao is None:
        return ("ERROR_INVALID_JOIN", frozenset())

    nova_str = f"({str_esq} INNER JOIN {str_dir} ON {condicao})"
    return (nova_str, tabelas_esq | tabelas_dir)


def sql_left(esq, dir_):
    str_esq, tabelas_esq = esq
    str_dir, tabelas_dir = dir_

    if not tabelas_esq or not tabelas_dir:
        return ("ERROR_INVALID_JOIN", frozenset())

    # =========================================================
    # NOVA REGRA: Impede tabelas duplicadas na mesma query
    # =========================================================
    if not tabelas_esq.isdisjoint(tabelas_dir):
        return ("ERROR_INVALID_JOIN", frozenset())

    condicao = _buscar_condicao(tabelas_esq, tabelas_dir)
    if condicao is None:
        return ("ERROR_INVALID_JOIN", frozenset())

    nova_str = f"({str_esq} LEFT JOIN {str_dir} ON {condicao})"
    return (nova_str, tabelas_esq | tabelas_dir)


def sql_select(tabela):
    str_tab, tabelas = tabela
    if not tabelas or str_tab == "ERROR_INVALID_JOIN":
        return "ERROR_INVALID_JOIN"
    return f"(SELECT {COLUNAS_ALVO} FROM {str_tab})"


for a in TABELAS:
    # Cada terminal agora carrega (nome_da_tabela, {nome_da_tabela}) —
    # o conjunto inicial de tabelas cobertas por essa folha da árvore.
    pset.addTerminal((a, frozenset([a])), Tabela, name=a)

pset.addPrimitive(sql_inner, [Tabela, Tabela], Tabela)
pset.addPrimitive(sql_left,  [Tabela, Tabela], Tabela)
pset.addPrimitive(sql_select, [Tabela], QueryFinal)

creator.create("FitnessMin", base.Fitness, weights=(-1.0,))
creator.create("Individual", gp.PrimitiveTree, fitness=creator.FitnessMin)

toolbox = base.Toolbox()

toolbox.register("expr", gp.genHalfAndHalf, pset=pset, min_=1, max_=2)
toolbox.register("individual", tools.initIterate, creator.Individual, toolbox.expr)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)

# Fundamental: compila a árvore abstrata em uma string SQL executável
toolbox.register("compile", gp.compile, pset=pset)


def simular_explain_do_banco(query_string):
    # Mantido só como fallback caso USE_REAL_DB=False (ver aviso no topo do
    # arquivo). Não reflete custo real — serve apenas para não travar testes
    # sem um Postgres configurado.
    return len(query_string) * 1.5


def custo_real_via_explain(query_limpa):
    with _conn.cursor() as cur:
        # A query já está limpa, basta rodar o EXPLAIN direto nela
        cur.execute(f"EXPLAIN (FORMAT JSON) {query_limpa}")
        plano = cur.fetchone()[0]
        return plano[0]["Plan"]["Total Cost"]

def calcular_penalidade_dados(df_banco: pd.DataFrame, df_csv: pd.DataFrame) -> float:
    penalidade = 0.0
    
    # 1. Penalidade por colunas diferentes
    colunas_banco = set(df_banco.columns)
    colunas_csv = set(df_csv.columns)
    
    so_banco = colunas_banco - colunas_csv
    so_csv = colunas_csv - colunas_banco
    
    # Adiciona peso alto para cada coluna faltando ou sobrando
    penalidade += (len(so_banco) + len(so_csv)) * 10000.0
    
    # Continua a análise apenas com as colunas em comum para não quebrar o código
    colunas_comuns = list(colunas_banco.intersection(colunas_csv))
    if not colunas_comuns:
        return penalidade + 50000.0 # Sem colunas úteis, penalidade extrema
        
    df_banco = df_banco[colunas_comuns]
    df_csv_comparacao = df_csv[colunas_comuns]
    
    # 2. Penalidade por diferença na quantidade de linhas
    diferenca_linhas = abs(len(df_banco) - len(df_csv_comparacao))
    penalidade += diferenca_linhas * 500.0
    
    # 3. Penalidade por diferença no conteúdo (se a quantidade de linhas for igual ou parecida)
    # Normaliza para string e ordena para ignorar a ordem, conforme seu script original
    df_banco_str = df_banco.astype(str).sort_values(by=colunas_comuns).reset_index(drop=True)
    df_csv_str = df_csv_comparacao.astype(str).sort_values(by=colunas_comuns).reset_index(drop=True)
    
    # Se os dataframes não forem idênticos, calculamos a diferença linha a linha
    if not df_banco_str.equals(df_csv_str):
        # Para evitar erros do método compare() se os tamanhos forem muito diferentes,
        # fazemos a comparação do tamanho mínimo
        min_len = min(len(df_banco_str), len(df_csv_str))
        
        if min_len > 0:
            diferencas = df_banco_str.iloc[:min_len].compare(df_csv_str.iloc[:min_len])
            penalidade += len(diferencas) * 100.0
            
    return penalidade

def evaluate_query(individual):
    try:
        query_string = toolbox.compile(expr=individual)

        if query_string == "ERROR_INVALID_JOIN" or not USE_REAL_DB or _conn is None:
            return (9999999.0,)

        query_limpa = query_string[1:-1] if query_string.startswith("(") else query_string
        
        try:
            # Passamos a query_limpa tanto para o EXPLAIN quanto para o Pandas
            custo_performance = custo_real_via_explain(query_limpa)
            df_banco = pd.read_sql_query(query_limpa, _conn)
            
        except Exception as e:
            # === DICA DE OURO: Descomente a linha abaixo para investigar erros do banco! ===
            print(f"\n[FALHA SQL] {query_limpa} \n[ERRO DO BANCO] {e}")
            _conn.rollback()
            return (8888888.0,)

        penalidade_dados = calcular_penalidade_dados(df_banco, df_alvo)
        fitness_final = penalidade_dados + (custo_performance / 1000000.0)

        return (fitness_final,)

    except Exception:
        if _conn is not None:
             _conn.rollback()
        return (9999999.0,)


toolbox.register("evaluate", evaluate_query)

toolbox.register("select", tools.selTournament, tournsize=2)  # Escolhe os pais
toolbox.register("mate", gp.cxOnePoint)                         # Troca galhos
toolbox.register("mutate", gp.mutUniform, expr=toolbox.expr, pset=pset)  # Muda galhos

# Impede que a árvore cresça com mais de 7 níveis de profundidade
toolbox.decorate("mate", gp.staticLimit(key=operator.attrgetter("height"), max_value=2))
toolbox.decorate("mutate", gp.staticLimit(key=operator.attrgetter("height"), max_value=2))


def main():
    random.seed(42)

    pop = toolbox.population(n=POPULACAO_INICIAL)
    hof = tools.HallOfFame(1)

    stats = tools.Statistics(lambda ind: ind.fitness.values)
    stats.register("avg", np.mean)
    stats.register("std", np.std)
    stats.register("min", np.min)
    stats.register("max", np.max)

    print("Iniciando a evolução das queries SQL...\n")

    pop, logbook = algorithms.eaSimple(pop, toolbox, cxpb=0.6, mutpb=0.2, ngen=GERACOES,
                                        stats=stats, halloffame=hof, verbose=True)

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