import operator
import math
import random
import numpy as np
from deap import algorithms, base, creator, tools, gp

# ---------------------------------------------------------------------------
# CONFIGURAÇÃO DE CONEXÃO COM O POSTGRES (para custo real via EXPLAIN)
# ---------------------------------------------------------------------------
# Se USE_REAL_DB = True, o script tenta conectar via psycopg2 e usar
# EXPLAIN (FORMAT JSON) para pegar o "Total Cost" estimado pelo planner.
# Se a conexão falhar ou USE_REAL_DB = False, cai de volta na simulação
# (deixada só como placeholder para não travar o desenvolvimento).
USE_REAL_DB = False

DB_CONFIG = dict(
    host="localhost",
    port=5432,
    dbname="seu_banco_aqui",
    user="seu_usuario_aqui",
    password="sua_senha_aqui",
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
TABELAS = ["addresses", "audit_log", "categories", "coupons", "order_coupons", "order_items", "orders", "payments",
           "product_suppliers", "product_variants", "products", "reviews", "shipments", "suppliers",
           "user_profiles", "users", "wishlist_items", "wishlists"]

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
    # CORREÇÃO: se alguma tabela já aparece dos dois lados (ex.: categories
    # de um lado e categories do outro), o join seria "categories INNER JOIN
    # categories" — inválido em SQL sem alias, que este modelo não suporta.
    # Isso também é o que impede, corretamente, o uso do auto-relacionamento
    # de categories (frozenset(["categories"])) documentado acima: sem
    # alias, essa relação nunca pode virar SQL válido aqui.
    if tabelas_esq & tabelas_dir:
        return None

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

    condicao = _buscar_condicao(tabelas_esq, tabelas_dir)
    if condicao is None:
        return ("ERROR_INVALID_JOIN", frozenset())

    nova_str = f"({str_esq} LEFT JOIN {str_dir} ON {condicao})"
    return (nova_str, tabelas_esq | tabelas_dir)


def sql_select(tabela):
    str_tab, tabelas = tabela
    if not tabelas or str_tab == "ERROR_INVALID_JOIN":
        return "ERROR_INVALID_JOIN"
    return f"(SELECT * FROM {str_tab})"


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

toolbox.register("expr", gp.genHalfAndHalf, pset=pset, min_=1, max_=4)
toolbox.register("individual", tools.initIterate, creator.Individual, toolbox.expr)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)

# Fundamental: compila a árvore abstrata em uma string SQL executável
toolbox.register("compile", gp.compile, pset=pset)


def simular_explain_do_banco(query_string):
    # Mantido só como fallback caso USE_REAL_DB=False (ver aviso no topo do
    # arquivo). Não reflete custo real — serve apenas para não travar testes
    # sem um Postgres configurado.
    return len(query_string) * 1.5


def custo_real_via_explain(query_string):
    """
    Executa EXPLAIN (FORMAT JSON) e extrai o Total Cost estimado pelo
    planner do Postgres. Precisa de USE_REAL_DB=True e de DB_CONFIG válido.
    """
    with _conn.cursor() as cur:
        cur.execute(f"EXPLAIN (FORMAT JSON) SELECT 1 FROM {query_string[len('(SELECT * FROM '):-1]}"
                    if query_string.startswith("(SELECT * FROM ") else f"EXPLAIN (FORMAT JSON) {query_string}")
        plano = cur.fetchone()[0]
        return plano[0]["Plan"]["Total Cost"]


def evaluate_query(individual):
    try:
        query_string = toolbox.compile(expr=individual)

        # Penalidade severa: a árvore montou um join impossível (tabelas sem
        # relação conhecida em RELACOES_VALIDAS)
        if query_string == "ERROR_INVALID_JOIN":
            return (9999999.0,)

        if USE_REAL_DB and _conn is not None:
            try:
                custo = custo_real_via_explain(query_string)
            except Exception:
                # Query sintaticamente válida pra nós mas o Postgres rejeitou
                # (ex.: alias ausente) — penaliza sem derrubar a evolução.
                return (9999999.0,)
        else:
            custo = simular_explain_do_banco(query_string)

        return (custo,)

    except Exception:
        return (9999999.0,)


toolbox.register("evaluate", evaluate_query)

toolbox.register("select", tools.selTournament, tournsize=5)  # Escolhe os pais
toolbox.register("mate", gp.cxOnePoint)                         # Troca galhos
toolbox.register("mutate", gp.mutUniform, expr=toolbox.expr, pset=pset)  # Muda galhos

# Impede que a árvore cresça com mais de 7 níveis de profundidade
toolbox.decorate("mate", gp.staticLimit(key=operator.attrgetter("height"), max_value=7))
toolbox.decorate("mutate", gp.staticLimit(key=operator.attrgetter("height"), max_value=7))


def main():
    random.seed(42)

    pop = toolbox.population(n=50)
    hof = tools.HallOfFame(1)

    stats = tools.Statistics(lambda ind: ind.fitness.values)
    stats.register("avg", np.mean)
    stats.register("std", np.std)
    stats.register("min", np.min)
    stats.register("max", np.max)

    print("Iniciando a evolução das queries SQL...\n")

    pop, logbook = algorithms.eaSimple(pop, toolbox, cxpb=0.6, mutpb=0.2, ngen=20,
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