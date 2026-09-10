import operator
import math
import random
import numpy as np
from deap import algorithms, base, creator, tools, gp

TABELAS = ["addresses", "audit_log", "categories", "coupons", "order_coupons", "order_items", "orders", "payments", "product_suppliers", "product_variants", "products",
           "reviews", "shipments", "suppliers", "user_profiles", "users", "wishlist_items", "wishlists"]

RELACOES_VALIDAS = {
    frozenset(["addresses", "users"]): "addresses.user_id = users.user_id",
    frozenset(["audit_log", "users"]): "audit_log.user_id = users.user_id",
    
    # Auto-relacionamento da tabela categories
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
    frozenset(["wishlists", "users"]): "wishlists.user_id = users.user_id"
}

# Classes vazias usadas apenas para tipagem no DEAP
class Tabela: pass
class Condicao: pass
class QueryFinal: pass

pset = gp.PrimitiveSetTyped("MAIN", [], QueryFinal)

def sql_inner(tabela_esq, tabela_dir):
    chave = frozenset([tabela_esq, tabela_dir])

    if chave in RELACOES_VALIDAS:
        condicao = RELACOES_VALIDAS[chave]
        return f"({tabela_esq} INNER JOIN {tabela_dir} ON {condicao})"
    else:
        return "ERROR_INVALID_JOIN"

def sql_left(tabela_esq, tabela_dir):
    chave = frozenset([tabela_esq, tabela_dir])

    if chave in RELACOES_VALIDAS:
        condicao = RELACOES_VALIDAS[chave]
        return f"({tabela_esq} LEFT JOIN {tabela_dir} ON {condicao})"
    else:
        return "ERROR_INVALID_JOIN"

def sql_select(tabela):
    return f"(SELECT * FROM {tabela})"

for a in TABELAS:
    pset.addTerminal(a, Tabela, name=a)

pset.addPrimitive(sql_inner, [Tabela, Tabela], Tabela)
pset.addPrimitive(sql_left,  [Tabela, Tabela], Tabela)
pset.addPrimitive(sql_select, [Tabela], QueryFinal)

creator.create("FitnessMin", base.Fitness, weights=(-1.0,))
creator.create("Individual", gp.PrimitiveTree, fitness=creator.FitnessMin)

toolbox = base.Toolbox()

toolbox.register("expr", gp.genHalfAndHalf, pset=pset, min_=1, max_=4)
toolbox.register("individual", tools.initIterate, creator.Individual, toolbox.expr)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)

# Fundamental: compila a árvore abstrata em uma string Python executável
toolbox.register("compile", gp.compile, pset=pset)


def simular_explain_do_banco(query_string):
    # SIMULAÇÃO: No mundo real, você enviaria "EXPLAIN " + query_string
    # para o banco de dados e leria o custo retornado.
    # Por enquanto, vamos fingir que queries maiores são mais caras.
    return len(query_string) * 1.5

def evaluate_query(individual):
    try:
        # AQUI ESTÁ A CORREÇÃO: O compile já devolve a string pronta!
        query_string = toolbox.compile(expr=individual) 
        
        # Penalidade Severa: A árvore montou um JOIN impossível
        if "ERROR_INVALID_JOIN" in query_string:
            return (9999999.0,) # Retorna uma tupla!
            
        # Avaliação Normal: Manda para o banco e pega o custo
        custo = simular_explain_do_banco(query_string)
        return (custo,)
        
    except Exception as e:
        # Pega erros inesperados
        return (9999999.0,)

# Registra a função de avaliação no toolbox
toolbox.register("evaluate", evaluate_query)

toolbox.register("select", tools.selTournament, tournsize=5) # Escolhe os pais
toolbox.register("mate", gp.cxOnePoint) # Troca galhos
toolbox.register("mutate", gp.mutUniform, expr=toolbox.expr, pset=pset) # Muda galhos

# Impede que a IA crie árvores com mais de 7 níveis de profundidade
toolbox.decorate("mate", gp.staticLimit(key=operator.attrgetter("height"), max_value=7))
toolbox.decorate("mutate", gp.staticLimit(key=operator.attrgetter("height"), max_value=7))


def main():
    # Inicializa uma semente aleatória para resultados reproduzíveis durante os testes
    random.seed(42)
    
    # 1. Cria a população inicial (50 queries aleatórias)
    pop = toolbox.population(n=50)
    
    # 2. Configura o Hall of Fame para guardar o melhor indivíduo absoluto de todas as gerações
    hof = tools.HallOfFame(1)
    
    # 3. Configura a coleta de estatísticas (Custo mínimo, média, etc.)
    # Isso imprimirá uma tabela agradável no console durante a evolução
    stats = tools.Statistics(lambda ind: ind.fitness.values)
    stats.register("avg", np.mean)
    stats.register("std", np.std)
    stats.register("min", np.min)
    stats.register("max", np.max)
    
    print("Iniciando a evolução das queries SQL...\n")
    
    # 4. Executa o algoritmo evolutivo
    # pop: População inicial
    # toolbox: Onde configuramos evaluate, mate, mutate, select
    # cxpb: 60% de chance de cruzamento (crossover) entre duas árvores
    # mutpb: 20% de chance de mutação em uma árvore
    # ngen: Número de gerações (iterações)
    pop, logbook = algorithms.eaSimple(pop, toolbox, cxpb=0.6, mutpb=0.2, ngen=20, 
                                       stats=stats, halloffame=hof, verbose=True)
    
    print("\nEvolução finalizada!")
    
    # 5. Extrai e compila a melhor query encontrada pelo Hall of Fame
    melhor_individuo = hof[0]
    
    # AQUI ESTÁ A CORREÇÃO: Pega a string direto
    melhor_query_string = toolbox.compile(expr=melhor_individuo)
    
    print("\n" + "="*50)
    print("MELHOR QUERY ENCONTRADA:")
    print("="*50)
    print(melhor_query_string)
    
    # Retorna as informações caso queira plotar gráficos de evolução depois
    return pop, logbook, hof

if __name__ == "__main__":
    main()