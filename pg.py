"""
Programação Genética para Otimização de Consultas (Join Ordering)
====================================================================
Implementação baseada em:
Stillger, M. & Spiliopoulou, M. "Genetic Programming in Database
Query Optimization" (Humboldt-Universität zu Berlin).

Ideias centrais do artigo replicadas aqui:
  - QEPs (Query Execution Plans) são representados DIRETAMENTE como
    árvores de junção (join trees), sem conversão para/de cromossomos.
  - Apenas ÁRVORES VÁLIDAS são permitidas:
      1) sem "cross products" (produtos cartesianos): a junção só pode
         ocorrer entre relações conectadas no grafo de consulta.
      2) sem "junções artificiais": cada relação e cada nó de junção
         aparece no máximo uma vez na árvore.
  - O operador γ (gamma) monta uma árvore válida a partir de uma lista
    de nós de junção e um conjunto de subárvores/relações.
  - Crossover troca subárvores entre dois pais preservando a validade
    (reconstrução via γ, como no Exemplo 1 do artigo).
  - Duas mutações: mutate1 (troca o algoritmo de junção de um nó) e
    mutate2 (troca a posição de um nó com seu pai, com "reparo").
  - Seleção fitness-proportionate (roleta), como em [Koza, 1991].

Requer: pip install deap
"""

import random
from copy import deepcopy
from deap import base, creator, tools

# ---------------------------------------------------------------
# 1. Grafo de consulta (query graph) e modelo de custo
# ---------------------------------------------------------------
# Baseado no schema de e-commerce (users, orders, products, ...).
# A consulta modelada aqui é análoga à view mv_product_sales_summary
# do schema, mas estendida com users/addresses/payments/coupons/reviews
# para gerar uma junção com várias tabelas (11 relações), no espírito
# do exemplo de 18 joins da Fig. 1 do artigo.
#
#   SELECT ...
#   FROM users u
#   JOIN addresses a        ON a.user_id = u.user_id
#   JOIN orders o            ON o.user_id = u.user_id
#   JOIN order_items oi      ON oi.order_id = o.order_id
#   JOIN product_variants pv ON pv.variant_id = oi.variant_id
#   JOIN products p          ON p.product_id = pv.product_id
#   JOIN categories c        ON c.category_id = p.category_id
#   JOIN payments pay        ON pay.order_id = o.order_id
#   JOIN order_coupons oc    ON oc.order_id = o.order_id
#   JOIN coupons cp          ON cp.coupon_id = oc.coupon_id
#   JOIN reviews r           ON r.product_id = p.product_id
#
# IMPORTANTE: o schema SQL não define cardinalidades reais das tabelas.
# Os valores abaixo são ESTIMATIVAS de um e-commerce de porte médio —
# substitua por `SELECT reltuples FROM pg_class WHERE relname = '...'`
# (ou COUNT(*) real) do seu banco para resultados fiéis.
RELATION_SIZES = {
    "users":            50_000,
    "addresses":        70_000,
    "orders":          200_000,
    "order_items":     500_000,
    "product_variants": 20_000,
    "products":          5_000,
    "categories":          200,
    "payments":        220_000,
    "order_coupons":    30_000,
    "coupons":             500,
    "reviews":          80_000,
}

# Arestas do grafo de consulta: pares de relações que PODEM ser unidas
# diretamente, refletindo as foreign keys reais do schema (evita
# produtos cartesianos, ver Def. 1 do artigo).
QUERY_GRAPH_EDGES = [
    ("users", "addresses"),          # addresses.user_id -> users
    ("users", "orders"),             # orders.user_id -> users
    ("orders", "order_items"),       # order_items.order_id -> orders
    ("order_items", "product_variants"),  # order_items.variant_id -> product_variants
    ("product_variants", "products"),     # product_variants.product_id -> products
    ("products", "categories"),      # products.category_id -> categories
    ("orders", "payments"),          # payments.order_id -> orders
    ("orders", "order_coupons"),     # order_coupons.order_id -> orders
    ("order_coupons", "coupons"),    # order_coupons.coupon_id -> coupons
    ("products", "reviews"),         # reviews.product_id -> products
]

RELATIONS = list(RELATION_SIZES.keys())
ALGORITHMS = ["nested_loop", "hash", "sort_merge"]

# Custo relativo de cada algoritmo de junção (fator multiplicativo simples,
# só para fins ilustrativos do modelo de custo "CM-1" do artigo).
ALGO_COST_FACTOR = {"nested_loop": 1.0, "hash": 0.6, "sort_merge": 0.75}


def relations_connected(rel_a, rel_b):
    """Verifica se duas relações têm aresta no grafo de consulta."""
    return (rel_a, rel_b) in QUERY_GRAPH_EDGES or (rel_b, rel_a) in QUERY_GRAPH_EDGES


# ---------------------------------------------------------------
# 2. Representação da árvore de junção (QEP)
# ---------------------------------------------------------------
class JoinNode:
    """Nó não-folha: representa uma junção entre duas subárvores."""

    def __init__(self, left, right, algorithm=None):
        self.left = left
        self.right = right
        self.algorithm = algorithm or random.choice(ALGORITHMS)

    def relations(self):
        """Conjunto de relações (folhas) contidas nesta subárvore."""
        return self.left.relations() | self.right.relations()

    def clone(self):
        return JoinNode(self.left.clone(), self.right.clone(), self.algorithm)


class Leaf:
    """Nó folha: representa uma relação base."""

    def __init__(self, relation):
        self.relation = relation

    def relations(self):
        return {self.relation}

    def clone(self):
        return Leaf(self.relation)


def is_valid_pair(subtree_a, subtree_b):
    """
    Verifica se duas subárvores podem ser unidas sem violar a
    Definição 1 do artigo (sem produto cartesiano, sem relação repetida).
    """
    rel_a, rel_b = subtree_a.relations(), subtree_b.relations()
    if rel_a & rel_b:  # relação repetida -> junção artificial
        return False
    # ao menos um par de relações entre as duas subárvores deve estar
    # conectado no grafo de consulta
    return any(relations_connected(x, y) for x in rel_a for y in rel_b)


def gamma_operator(fragments):
    """
    Operador γ do artigo (Definição 4): recebe uma lista de fragmentos
    (folhas e/ou subárvores já formadas) e os combina aleatoriamente,
    respeitando a validade, até restar uma única árvore.
    Retorna None se não for possível montar uma árvore válida.
    """
    fragments = list(fragments)
    random.shuffle(fragments)

    # tenta repetidamente encontrar pares válidos até sobrar 1 fragmento
    guard = 0
    while len(fragments) > 1 and guard < 500:
        guard += 1
        a, b = random.sample(fragments, 2)
        if is_valid_pair(a, b):
            fragments.remove(a)
            fragments.remove(b)
            fragments.append(JoinNode(a, b))
    return fragments[0] if len(fragments) == 1 else None


def random_valid_tree(relations=None):
    """Gera uma árvore de junção válida aleatória (indivíduo inicial)."""
    relations = relations or RELATIONS
    leaves = [Leaf(r) for r in relations]
    tree = gamma_operator(leaves)
    if tree is None:
        # fallback: reordena e tenta de novo (grafo pode exigir ordem específica)
        return random_valid_tree(relations)
    return tree


# ---------------------------------------------------------------
# 3. Utilitários de árvore (postorder, coleta de nós, etc.)
# ---------------------------------------------------------------
def postorder(node, acc=None):
    """Lista de nós (join-nodes e folhas) em ordem pós-ordem."""
    if acc is None:
        acc = []
    if isinstance(node, JoinNode):
        postorder(node.left, acc)
        postorder(node.right, acc)
    acc.append(node)
    return acc


def collect_join_nodes(node, acc=None):
    """Coleta apenas os nós de junção (não-folhas) da árvore."""
    if acc is None:
        acc = []
    if isinstance(node, JoinNode):
        collect_join_nodes(node.left, acc)
        collect_join_nodes(node.right, acc)
        acc.append(node)
    return acc


def random_subtree(tree):
    """Seleciona aleatoriamente uma subárvore (nó de junção) da árvore."""
    join_nodes = collect_join_nodes(tree)
    return random.choice(join_nodes) if join_nodes else tree


# ---------------------------------------------------------------
# 4. Crossover (Definição 5 do artigo)
# ---------------------------------------------------------------
def crossover(t1, t2):
    """
    crossover(T1, S1, T2, S2): seleciona uma subárvore em cada pai e
    monta duas novas árvores usando o operador γ, preservando a
    estrutura remanescente de cada pai e inserindo intacta a subárvore
    selecionada do OUTRO pai.
    """
    s1 = random_subtree(t1)
    s2 = random_subtree(t2)

    def build_offspring(parent, foreign_subtree):
        parent_leaves = parent.relations()
        foreign_leaves = foreign_subtree.relations()

        # remove da árvore-pai os fragmentos que colidem com o que
        # será inserido da subárvore estrangeira
        remaining_relations = parent_leaves - foreign_leaves
        if not remaining_relations:
            return foreign_subtree.clone()

        fragments = [Leaf(r) for r in remaining_relations]
        fragments.append(foreign_subtree.clone())
        child = gamma_operator(fragments)
        return child if child is not None else parent.clone()

    ng1 = build_offspring(t1, s2)
    ng2 = build_offspring(t2, s1)
    return ng1, ng2


# ---------------------------------------------------------------
# 5. Mutações
# ---------------------------------------------------------------
def mutate1(tree):
    """Troca o algoritmo de junção de um nó escolhido aleatoriamente."""
    join_nodes = collect_join_nodes(tree)
    if not join_nodes:
        return tree
    node = random.choice(join_nodes)
    node.algorithm = random.choice([a for a in ALGORITHMS if a != node.algorithm])
    return tree


def mutate2(tree):
    """
    Troca a posição de um nó com a de seu pai (repositioning).
    Se o resultado for inválido, refaz a subárvore com o operador γ
    (equivalente à ação de "reparo" mencionada no artigo).
    """
    join_nodes = collect_join_nodes(tree)
    if len(join_nodes) < 2:
        return tree
    node = random.choice(join_nodes)
    leaves = [Leaf(r) for r in node.relations()]
    repaired = gamma_operator(leaves)
    if repaired is not None:
        node.left, node.right = repaired.left, repaired.right
        node.algorithm = random.choice(ALGORITHMS)
    return tree


def mutate(individual):
    if random.random() < 0.5:
        return (mutate1(individual),)
    return (mutate2(individual),)


# ---------------------------------------------------------------
# 6. Modelo de custo / função de fitness (seção 3.3 do artigo)
# ---------------------------------------------------------------
def estimate_cost(node):
    """
    Modelo de custo simplificado (análogo ao 'CM-1' do artigo, sem
    pipeline): custo de um nó = custo de produzir suas entradas +
    custo de processar a junção, ponderado pelo algoritmo escolhido.

    Como praticamente todas as arestas do grafo de consulta deste
    schema são junções FK -> PK (ex.: order_items.order_id -> orders),
    a cardinalidade de saída é aproximada pelo tamanho do lado "muitos"
    da relação (cada linha filha casa com no máximo uma linha pai),
    em vez do produto bruto left_card * right_card usado no exemplo
    genérico anterior — que explode com volumes reais de e-commerce.
    """
    if isinstance(node, Leaf):
        size = RELATION_SIZES[node.relation]
        return size, size

    left_card, left_cost = estimate_cost(node.left)
    right_card, right_cost = estimate_cost(node.right)

    output_card = max(left_card, right_card)  # aproximação FK -> PK
    processing_cost = (left_card + right_card) * ALGO_COST_FACTOR[node.algorithm]

    total_cost = left_cost + right_cost + processing_cost
    return output_card, total_cost


def evaluate(individual):
    _, cost = estimate_cost(individual)
    return (cost,)  # DEAP espera uma tupla


# ---------------------------------------------------------------
# 7. Configuração do DEAP
# ---------------------------------------------------------------
creator.create("FitnessMin", base.Fitness, weights=(-1.0,))  # minimizar custo
creator.create("Individual", JoinNode, fitness=creator.FitnessMin)


def make_individual():
    tree = random_valid_tree()
    ind = creator.Individual(tree.left, tree.right, tree.algorithm) \
        if isinstance(tree, JoinNode) else tree
    return ind


def as_individual(tree):
    """Garante que uma árvore resultante de crossover/mutação seja
    devolvida como creator.Individual (necessário para o DEAP rastrear
    a fitness)."""
    if isinstance(tree, creator.Individual):
        return tree
    return creator.Individual(tree.left, tree.right, tree.algorithm)


def do_crossover(t1, t2):
    c1, c2 = crossover(t1, t2)
    return as_individual(c1), as_individual(c2)


def select_fitness_proportionate(population, k):
    """
    Seleção fitness-proporcional para MINIMIZAÇÃO de custo, como
    descrito na seção "Selection" do artigo (adotada de [Koza, 1991]).

    tools.selRoulette do DEAP monta a roleta usando o valor BRUTO de
    fitness.values[0] como tamanho da fatia — ou seja, assume que
    "maior valor = melhor", o que é correto para MAXIMIZAÇÃO. Como
    nosso fitness é custo (queremos MINIMIZAR), usar selRoulette
    diretamente inverte a pressão seletiva: indivíduos com custo alto
    (piores) recebem fatias maiores da roleta e são escolhidos com
    muito mais frequência que os de custo baixo (foi o que causou o
    platô artificial observado: o melhor indivíduo nunca é superado
    porque os pais escolhidos tendem a ser os piores da população).

    Aqui invertemos o peso: quanto MENOR o custo, MAIOR a fatia.
    """
    costs = [ind.fitness.values[0] for ind in population]
    worst = max(costs)
    # peso = "distância" até o pior custo da população; +1 evita peso zero
    weights = [(worst - c) + 1.0 for c in costs]
    total = sum(weights)

    chosen = []
    for _ in range(k):
        pick = random.uniform(0, total)
        acc = 0.0
        for ind, w in zip(population, weights):
            acc += w
            if acc >= pick:
                chosen.append(ind)
                break
    return chosen


toolbox = base.Toolbox()
toolbox.register("individual", make_individual)
toolbox.register("population", tools.initRepeat, list, toolbox.individual)
toolbox.register("evaluate", evaluate)
toolbox.register("mate", do_crossover)
toolbox.register("mutate", mutate)
toolbox.register("select", select_fitness_proportionate)


# ---------------------------------------------------------------
# 8. Laço evolutivo (crossover 90% / mutação 5% / reprodução 5%,
#    conforme descrito na seção "Selection" do artigo)
# ---------------------------------------------------------------
def run_gp(pop_size=100, generations=50, cx_rate=0.90, mut_rate=0.05, elitism=2):
    population = toolbox.population(n=pop_size)

    for ind in population:
        ind.fitness.values = toolbox.evaluate(ind)

    for gen in range(generations):
        # elitismo: preserva os melhores indivíduos da geração atual
        elite = [deepcopy(ind) for ind in tools.selBest(population, elitism)]

        selected = toolbox.select(population, pop_size)
        offspring = []

        while len(offspring) < pop_size - elitism:
            roll = random.random()
            if roll < cx_rate:
                p1, p2 = random.sample(selected, 2)
                c1, c2 = toolbox.mate(p1, p2)
                offspring.extend([c1, c2])
            elif roll < cx_rate + mut_rate:
                parent = deepcopy(random.choice(selected))
                offspring.append(toolbox.mutate(parent)[0])
            else:
                offspring.append(deepcopy(random.choice(selected)))

        offspring = offspring[: pop_size - elitism] + elite
        for ind in offspring:
            ind.fitness.values = toolbox.evaluate(ind)

        population = offspring
        best = tools.selBest(population, 1)[0]
        print(f"Geração {gen + 1:2d} | Melhor custo: {best.fitness.values[0]:.2f}")

    return tools.selBest(population, 1)[0]


def print_tree(node, indent=0):
    pad = "  " * indent
    if isinstance(node, Leaf):
        print(f"{pad}{node.relation}")
    else:
        print(f"{pad}JOIN [{node.algorithm}]")
        print_tree(node.left, indent + 1)
        print_tree(node.right, indent + 1)


# ---------------------------------------------------------------
# 9. Geração de SQL para validar o QEP no PostgreSQL real
# ---------------------------------------------------------------
# Condição de junção (equi-join) para cada aresta do grafo de consulta,
# refletindo as foreign keys reais do schema.
JOIN_CONDITIONS = {
    frozenset({"users", "addresses"}):        "addresses.user_id = users.user_id",
    frozenset({"users", "orders"}):           "orders.user_id = users.user_id",
    frozenset({"orders", "order_items"}):     "order_items.order_id = orders.order_id",
    frozenset({"order_items", "product_variants"}):
        "order_items.variant_id = product_variants.variant_id",
    frozenset({"product_variants", "products"}):
        "product_variants.product_id = products.product_id",
    frozenset({"products", "categories"}):    "products.category_id = categories.category_id",
    frozenset({"orders", "payments"}):        "payments.order_id = orders.order_id",
    frozenset({"orders", "order_coupons"}):   "order_coupons.order_id = orders.order_id",
    frozenset({"order_coupons", "coupons"}):  "order_coupons.coupon_id = coupons.coupon_id",
    frozenset({"products", "reviews"}):       "reviews.product_id = products.product_id",
}

# Dica de algoritmo do Postgres para cada nome usado no nosso modelo.
# Requer a extensão pg_hint_plan (opcional); sem ela, os comentários
# são apenas informativos e o Postgres decide o algoritmo sozinho.
ALGO_HINT_NAME = {"nested_loop": "NestLoop", "hash": "HashJoin", "sort_merge": "MergeJoin"}


def _join_condition(rel_set_a, rel_set_b):
    """Encontra a condição de FK entre QUALQUER par de relações dos
    dois lados do join (cobre o caso em que um lado já é uma subárvore
    com várias tabelas)."""
    for a in rel_set_a:
        for b in rel_set_b:
            key = frozenset({a, b})
            if key in JOIN_CONDITIONS:
                return JOIN_CONDITIONS[key]
    raise ValueError(f"Nenhuma FK conhecida entre {rel_set_a} e {rel_set_b}")


def tree_to_sql_from_clause(node):
    """
    Gera a cláusula FROM com JOINs explícitos e aninhados EXATAMENTE
    na ordem da árvore do QEP (parênteses preservam a ordem).
    Use com `SET join_collapse_limit = 1;` para impedir o Postgres
    de reordenar os joins por conta própria.
    """
    if isinstance(node, Leaf):
        return node.relation, {node.relation}

    left_sql, left_rels = tree_to_sql_from_clause(node.left)
    right_sql, right_rels = tree_to_sql_from_clause(node.right)
    condition = _join_condition(left_rels, right_rels)
    combined_sql = f"({left_sql} JOIN {right_sql} ON {condition})"
    return combined_sql, left_rels | right_rels


def tree_to_explain_sql(tree):
    """Monta um EXPLAIN (ANALYZE, BUFFERS) completo, pronto para colar
    no pgAdmin, respeitando a ordem de junção exata do indivíduo."""
    from_clause, _ = tree_to_sql_from_clause(tree)
    algos = ", ".join(sorted({ALGO_HINT_NAME[n.algorithm] for n in collect_join_nodes(tree)}))
    sql = (
        "-- Força o Postgres a NÃO reordenar os joins escritos abaixo:\n"
        "SET join_collapse_limit = 1;\n"
        "SET from_collapse_limit = 1;\n\n"
        f"-- Algoritmos sugeridos pelo QEP: {algos}\n"
        "-- (para forçar de fato o algoritmo por nó, é preciso a extensão\n"
        "--  pg_hint_plan; sem ela, o Postgres escolhe hash/nested/merge\n"
        "--  sozinho para cada join, mesmo respeitando a ordem)\n\n"
        "EXPLAIN (ANALYZE, BUFFERS)\n"
        "SELECT users.user_id, products.product_id, orders.order_id\n"
        f"FROM {from_clause};\n\n"
        "RESET join_collapse_limit;\n"
        "RESET from_collapse_limit;"
    )
    return sql


if __name__ == "__main__":
    random.seed(42)
    best_qep = run_gp(pop_size=60, generations=30)
    print("\nMelhor QEP encontrado:")
    print_tree(best_qep)
    print(f"\nCusto estimado (unidade abstrata do modelo GP): {best_qep.fitness.values[0]:.2f}")

    print("\n" + "=" * 70)
    print("SQL para validar este QEP no PostgreSQL real (cole no pgAdmin):")
    print("=" * 70)
    print(tree_to_explain_sql(best_qep))