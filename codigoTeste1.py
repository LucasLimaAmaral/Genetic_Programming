import math
import operator
import random
from collections import Counter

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
GERACOES = 10
POPULACAO_INICIAL = 300
ALTURA_MAXIMA_ARVORE = 7 # Ajustado para suportar apenas as tabelas ativas sem repetir
_cache_fitness = {}

# -----------------------------------------------------------------------------
# Configuração do fitness
# -----------------------------------------------------------------------------
# Faixas: indivíduo VÁLIDO cai em [0.0, 1.0]; INVÁLIDO cai em [1.0, 2.0].
# Assim todo válido vence todo inválido, mas os inválidos ainda têm gradiente
# entre si (em vez de todos empatarem em infinito e o torneio virar sorteio).

# Pesos do fitness de indivíduos válidos (devem somar 1.0)
PESO_COLUNAS = 0.45   # o schema projetado bate com o do CSV alvo?
PESO_LINHAS  = 0.15   # a cardinalidade bate?
PESO_DADOS   = 0.35   # o conteúdo das colunas em comum bate?
PESO_CUSTO   = 0.05   # desempate por custo do plano

# Pesos do fitness estrutural (aplicado a indivíduos inválidos)
PESO_COBERTURA = 0.60  # quantas tabelas do alvo a árvore contém
PESO_EXCESSO   = 0.20  # quantas tabelas irrelevantes ela carrega
PESO_REPETICAO = 0.20  # quantos terminais repetidos (causa comum de join inválido)

# Recall de colunas > 1 favorece incluir a coluna certa mais do que evitar a errada.
BETA_RECALL = 2.0

# Custo do EXPLAIN acima do qual o termo de desempenho satura em 0.
CUSTO_REFERENCIA = 5_000_000.0

# Comparação de dados: quantas linhas trazer de cada lado.
LIMITE_LINHAS_COMPARACAO = 2000

# Só executa a query de fato se a projeção já tiver esse recall mínimo das
# colunas do CSV. Evita 3000 execuções por geração.
RECALL_MINIMO_PARA_EXECUTAR = 0.50

# Tabelas que a consulta alvo usa. Serve de gradiente para os inválidos.
TABELAS_ALVO = frozenset({
    "users", "orders", "order_items", "product_variants",
    "products", "categories", "reviews",
})

# Ordem de prioridade para resolver aliases duplicados entre tabelas.
# A tabela "dona" do conceito vem primeiro: users antes de orders para id_user,
# products antes de product_variants para id_produto, etc.
# Em LEFT JOIN isso também garante que fica o lado que não vira NULL.
ORDEM_PRIORIDADE = [
    "users", "user_profiles", "addresses",
    "categories", "products", "product_variants",
    "suppliers", "product_suppliers",
    "orders", "order_items", "payments", "shipments",
    "reviews", "wishlists", "wishlist_items",
    "coupons", "audit_log",
]

# Se o CSV alvo foi gerado com nomes diferentes dos aliases do dicionário
# COLUNAS, mapeie aqui: {"nome_no_csv": "alias_do_dicionario"}.
# O ideal, porém, é regerar o CSV usando os mesmos aliases.
MAPA_RENOMEIA_CSV = {
    # "full_name":     "nome_user",
    # "product_name":  "nome_produto",
    # "category_name": "nome_categoria",
    # "variant_sku":   "sku_variante",
    # "rating":        "nota",
    # "comment":       "comentario",
}

COLUNAS = {

    "users": {
        "user_id": "users.user_id AS id_user",
        "full_name": "users.full_name AS nome_user",
        "email": "users.email AS email_user",
        "status": "users.status AS status_user",
        "created_at": "users.created_at AS data_cadastro_user"
    },

    "user_profiles": {
        "user_id": "user_profiles.user_id AS id_user",
        "birth_date": "user_profiles.birth_date AS nascimento_user",
        "phone": "user_profiles.phone AS telefone_user",
        "loyalty_points": "user_profiles.loyalty_points AS pontos_fidelidade"
    },

    "addresses": {
        "address_id": "addresses.address_id AS id_endereco",
        "user_id": "addresses.user_id AS id_user",
        "label": "addresses.label AS tipo_endereco",
        "street": "addresses.street AS rua",
        "number": "addresses.number AS numero",
        "city": "addresses.city AS cidade",
        "state": "addresses.state AS estado",
        "zip_code": "addresses.zip_code AS cep",
        "country": "addresses.country AS pais",
        "is_default": "addresses.is_default AS endereco_principal"
    },

    "orders": {
        "order_id": "orders.order_id AS id_pedido",
        "user_id": "orders.user_id AS id_user",
        "address_id": "orders.address_id AS id_endereco",
        "status": "orders.status AS status_pedido",
        "total_amount": "orders.total_amount AS valor_pedido",
        "created_at": "orders.created_at AS data_pedido"
    },

    "order_items": {
        "order_id": "order_items.order_id AS id_pedido",
        "item_seq": "order_items.item_seq AS sequencia_item",
        "variant_id": "order_items.variant_id AS id_variante",
        "quantity": "order_items.quantity AS quantidade",
        "unit_price": "order_items.unit_price AS preco_unitario"
    },

    "payments": {
        "payment_id": "payments.payment_id AS id_pagamento",
        "order_id": "payments.order_id AS id_pedido",
        "method": "payments.method AS metodo_pagamento",
        "amount": "payments.amount AS valor_pagamento",
        "status": "payments.status AS status_pagamento",
        "processed_at": "payments.processed_at AS data_pagamento"
    },

    "shipments": {
        "order_id": "shipments.order_id AS id_pedido",
        "carrier": "shipments.carrier AS transportadora",
        "tracking_code": "shipments.tracking_code AS codigo_rastreio",
        "shipped_at": "shipments.shipped_at AS data_envio",
        "delivered_at": "shipments.delivered_at AS data_entrega",
        "status": "shipments.status AS status_entrega"
    },

    "products": {
        "product_id": "products.product_id AS id_produto",
        "category_id": "products.category_id AS id_categoria",
        "sku": "products.sku AS sku_produto",
        "name": "products.name AS nome_produto",
        "description": "products.description AS descricao_produto",
        "base_price": "products.base_price AS preco_base",
        "is_active": "products.is_active AS produto_ativo",
        "created_at": "products.created_at AS data_criacao_produto"
    },

    "product_variants": {
        "variant_id": "product_variants.variant_id AS id_variante",
        "product_id": "product_variants.product_id AS id_produto",
        "variant_sku": "product_variants.variant_sku AS sku_variante",
        "size": "product_variants.size AS tamanho",
        "color": "product_variants.color AS cor",
        "price_delta": "product_variants.price_delta AS variacao_preco",
        "stock_qty": "product_variants.stock_qty AS estoque"
    },

    "categories": {
        "category_id": "categories.category_id AS id_categoria",
        "parent_id": "categories.parent_id AS id_categoria_pai",
        "name": "categories.name AS nome_categoria",
        "slug": "categories.slug AS slug_categoria",
        "depth": "categories.depth AS profundidade"
    },

    "reviews": {
        "review_id": "reviews.review_id AS id_avaliacao",
        "product_id": "reviews.product_id AS id_produto",
        "user_id": "reviews.user_id AS id_user",
        "rating": "reviews.rating AS nota",
        "comment": "reviews.comment AS comentario",
        "created_at": "reviews.created_at AS data_avaliacao"
    },

    "suppliers": {
        "supplier_id": "suppliers.supplier_id AS id_fornecedor",
        "company_name": "suppliers.company_name AS nome_fornecedor",
        "contact_email": "suppliers.contact_email AS email_fornecedor",
        "country": "suppliers.country AS pais_fornecedor",
        "rating": "suppliers.rating AS nota_fornecedor"
    },

    "product_suppliers": {
        "product_id": "product_suppliers.product_id AS id_produto",
        "supplier_id": "product_suppliers.supplier_id AS id_fornecedor",
        "supply_price": "product_suppliers.supply_price AS preco_fornecimento",
        "lead_time_days": "product_suppliers.lead_time_days AS prazo_fornecimento"
    },

    "wishlists": {
        "wishlist_id": "wishlists.wishlist_id AS id_wishlist",
        "user_id": "wishlists.user_id AS id_user",
        "name": "wishlists.name AS nome_wishlist",
        "created_at": "wishlists.created_at AS data_criacao"
    },

    "wishlist_items": {
        "wishlist_id": "wishlist_items.wishlist_id AS id_wishlist",
        "product_id": "wishlist_items.product_id AS id_produto",
        "added_at": "wishlist_items.added_at AS data_adicao"
    },

    "coupons": {
        "coupon_id": "coupons.coupon_id AS id_cupom",
        "code": "coupons.code AS codigo_cupom",
        "discount_pct": "coupons.discount_pct AS percentual_desconto",
        "valid_from": "coupons.valid_from AS inicio_validade",
        "valid_until": "coupons.valid_until AS fim_validade",
        "max_uses": "coupons.max_uses AS limite_uso"
    },

    "audit_log": {
        "log_id": "audit_log.log_id AS id_log",
        "user_id": "audit_log.user_id AS id_user",
        "entity_type": "audit_log.entity_type AS tipo_entidade",
        "entity_id": "audit_log.entity_id AS id_entidade",
        "action": "audit_log.action AS acao",
        "created_at": "audit_log.created_at AS data_log"
    }
}

#  JOIN orders
#         ON orders.user_id = users.user_id
#     JOIN order_items
#         ON order_items.order_id = orders.order_id
#     JOIN product_variants
#         ON product_variants.variant_id = order_items.variant_id
#     JOIN products
#         ON products.product_id = product_variants.product_id
#     JOIN categories
#         ON categories.category_id = products.category_id
#     LEFT JOIN reviews
#         ON reviews.product_id = products.product_id
#         AND reviews.user_id = users.user_id;

TABELAS = [
    # "addresses", 
    # "audit_log", 
    "categories", 
    # "coupons", 
    # "order_coupons", 
    "order_items", 
    "orders", 
    # "payments",
    # "product_suppliers", 
    "product_variants", 
    "products", 
    "reviews", 
    "shipments", 
    "suppliers",
    "user_profiles", 
    "users", 
    "wishlist_items", 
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
# 1.B PROJEÇÃO DINÂMICA (resolve colunas equivalentes entre tabelas)
# =============================================================================
def _alias_de(expressao: str) -> str:
    """Extrai o alias de 'tabela.coluna AS alias'."""
    if " AS " in expressao:
        return expressao.rsplit(" AS ", 1)[1].strip()
    return expressao.rsplit(".", 1)[-1].strip()


# Ordem efetiva: prioridade declarada + qualquer tabela não listada.
_ORDEM_EFETIVA = ORDEM_PRIORIDADE + [t for t in COLUNAS if t not in ORDEM_PRIORIDADE]


def montar_projecao(tabelas_presentes) -> dict:
    """
    Retorna {alias: expressao_sql} para o conjunto de tabelas da árvore.

    Aliases duplicados (id_user, id_pedido, id_produto...) só aparecem em
    pares PK/FK, e a condição de junção garante que os valores são iguais.
    Então manter apenas uma ocorrência é lossless. O `setdefault` percorrendo
    ORDEM_PRIORIDADE faz com que a tabela dona do conceito fique com o alias.
    """
    escolhidas = {}
    for tabela in _ORDEM_EFETIVA:
        if tabela not in tabelas_presentes:
            continue
        for expressao in COLUNAS.get(tabela, {}).values():
            escolhidas.setdefault(_alias_de(expressao), expressao)
    return escolhidas


def aliases_de(tabelas_presentes) -> frozenset:
    """Aliases que a árvore projetaria — calculável sem tocar no banco."""
    return frozenset(montar_projecao(tabelas_presentes).keys())


# =============================================================================
# 2. INICIALIZAÇÃO DE DADOS E CONEXÃO (ESTADO GLOBAL)
# =============================================================================
# 2.1 Carregamento do CSV Alvo
try:
    df_alvo = pd.read_csv(CAMINHO_CSV)
    if MAPA_RENOMEIA_CSV:
        df_alvo = df_alvo.rename(columns=MAPA_RENOMEIA_CSV)
except Exception as e:
    print(f"Erro ao carregar o CSV alvo: {e}")
    df_alvo = pd.DataFrame()

COLUNAS_ALVO_SET = frozenset(df_alvo.columns)

# Diagnóstico: se o CSV não usa os mesmos aliases do dicionário COLUNAS,
# a interseção é vazia e TODO indivíduo recebe a nota mínima de colunas.
_UNIVERSO_ALIASES = aliases_de(set(COLUNAS.keys()))
_orfas = COLUNAS_ALVO_SET - _UNIVERSO_ALIASES
if _orfas:
    print(
        "[AVISO] Colunas do CSV que nenhuma tabela consegue produzir: "
        f"{sorted(_orfas)}\n"
        "        Regere o CSV com os aliases do dicionário COLUNAS ou "
        "preencha MAPA_RENOMEIA_CSV."
    )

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
    """
    Monta o SELECT a partir das tabelas efetivamente presentes na árvore.
    Retorna (query, tabelas, aliases) para o fitness não precisar reparsear.
    """
    str_tab, tabelas = tabela
    if not tabelas or str_tab == "ERROR_INVALID_JOIN":
        return ("ERROR_INVALID_JOIN", frozenset(), frozenset())

    projecao = montar_projecao(tabelas)
    if not projecao:
        return ("ERROR_INVALID_JOIN", frozenset(), frozenset())

    aliases = sorted(projecao)
    lista = ", ".join(projecao[a] for a in aliases)
    return (f"SELECT {lista} FROM {str_tab}", tabelas, frozenset(aliases))


# =============================================================================
# 4. FUNÇÕES DE AVALIAÇÃO (FITNESS)
# =============================================================================
# Estratégia em fases, da mais barata para a mais cara:
#   Fase 0 — estrutura da árvore (sem banco, sem SQL)
#   Fase 1 — similaridade de colunas a partir da projeção (sem banco)
#   Fase 2 — EXPLAIN: custo do plano + estimativa de linhas (barato)
#   Fase 3 — execução da query e comparação de conteúdo (caro)
# Quem não passa da fase 1 recebe o termo de dados no pior valor, mas continua
# comparável com os demais: ninguém recebe infinito.


def tabelas_do_individuo(individual):
    """Nomes de tabela dos terminais da árvore, com repetições."""
    return [no.name for no in individual if isinstance(no, gp.Terminal)]


def fitness_estrutural(nomes_tabelas) -> float:
    """
    Nota para indivíduos que nem chegam a gerar SQL válido. Faixa [1.0, 2.0].

    Sem isso, todos os inválidos empatam e o torneio vira sorteio — que é
    exatamente o motivo de a população não sair do lugar.
    """
    conjunto = frozenset(nomes_tabelas)
    total = max(len(nomes_tabelas), 1)

    cobertura = (len(conjunto & TABELAS_ALVO) / len(TABELAS_ALVO)) if TABELAS_ALVO else 0.0
    excesso = len(conjunto - TABELAS_ALVO) / max(len(TABELAS), 1)
    repeticao = (len(nomes_tabelas) - len(conjunto)) / total

    return 1.0 + (
        PESO_COBERTURA * (1.0 - cobertura)
        + PESO_EXCESSO * min(1.0, excesso)
        + PESO_REPETICAO * min(1.0, repeticao)
    )


def score_colunas(aliases_individuo, aliases_alvo) -> float:
    """
    F-beta entre o schema projetado e o do CSV. Em [0, 1], maior é melhor.

    Beta > 1 pesa mais o recall: deixar de projetar uma coluna do alvo dói
    mais do que projetar uma coluna a mais. É o oposto do -10000 por coluna
    divergente, que inviabilizava qualquer candidato parcial.
    """
    if not aliases_individuo or not aliases_alvo:
        return 0.0
    intersecao = len(aliases_individuo & aliases_alvo)
    if intersecao == 0:
        return 0.0
    precisao = intersecao / len(aliases_individuo)
    recall = intersecao / len(aliases_alvo)
    b2 = BETA_RECALL ** 2
    return ((1 + b2) * precisao * recall) / (b2 * precisao + recall)


def score_linhas(linhas_individuo, linhas_alvo) -> float:
    """Erro relativo de cardinalidade, convertido em nota [0, 1]."""
    if linhas_alvo <= 0:
        return 1.0 if linhas_individuo <= 0 else 0.0
    return 1.0 - min(1.0, abs(linhas_individuo - linhas_alvo) / linhas_alvo)


def score_custo(custo) -> float:
    """Custo do plano em escala log, normalizado. Peso baixo: é desempate."""
    if custo is None:
        return 0.0
    return max(0.0, 1.0 - math.log1p(max(custo, 0.0)) / math.log1p(CUSTO_REFERENCIA))


def _normalizar_para_comparacao(df: pd.DataFrame, colunas) -> pd.DataFrame:
    """Alinha tipos e formatação dos dois lados antes de comparar."""
    saida = df[list(colunas)].copy()
    for col in colunas:
        serie = saida[col]
        if pd.api.types.is_numeric_dtype(serie):
            saida[col] = serie.round(2)
        elif pd.api.types.is_datetime64_any_dtype(serie):
            saida[col] = pd.to_datetime(serie, errors="coerce")
        else:
            # Heurística por alias (o dicionário usa nomes em português)
            if any(p in col for p in ("data_", "nascimento", "_at")):
                convertido = pd.to_datetime(serie, errors="coerce")
                if convertido.notna().any():
                    saida[col] = convertido
    return saida.astype(str).apply(lambda s: s.str.strip())


def score_dados(df_banco: pd.DataFrame, df_csv: pd.DataFrame, colunas_comuns) -> float:
    """
    Jaccard de multiconjunto sobre as linhas restritas às colunas em comum.

    Substitui o `equals()` binário: em vez de "igual ou não", devolve a fração
    de linhas coincidentes, o que dá gradiente contínuo para a evolução subir.
    """
    if not colunas_comuns or df_banco.empty or df_csv.empty:
        return 0.0

    colunas = sorted(colunas_comuns)
    try:
        a = _normalizar_para_comparacao(df_banco, colunas)
        b = _normalizar_para_comparacao(df_csv, colunas)
    except Exception:
        return 0.0

    conta_a = Counter(a.itertuples(index=False, name=None))
    conta_b = Counter(b.itertuples(index=False, name=None))

    intersecao = sum((conta_a & conta_b).values())
    uniao = sum((conta_a | conta_b).values())
    return (intersecao / uniao) if uniao else 0.0


def plano_via_explain(query_limpa):
    """Devolve (custo_total, linhas_estimadas). Barato: não executa a query."""
    with _conn.cursor() as cur:
        cur.execute(f"EXPLAIN (FORMAT JSON) {query_limpa}")
        plano = cur.fetchone()[0][0]["Plan"]
        return plano["Total Cost"], plano.get("Plan Rows", 0)


def _query_de_comparacao(query_limpa, colunas_comuns) -> str:
    """
    Envelopa a query com ORDER BY determinístico + LIMIT, para não puxar
    milhões de linhas por indivíduo. O ORDER BY é necessário: sem ele o LIMIT
    devolve linhas arbitrárias e a comparação vira ruído.
    """
    ordem = ", ".join(f'"{c}"' for c in sorted(colunas_comuns))
    return (
        f"SELECT * FROM ({query_limpa}) AS sub "
        f"ORDER BY {ordem} LIMIT {LIMITE_LINHAS_COMPARACAO}"
    )


def combinar(s_colunas, s_linhas, s_dados, s_custo) -> float:
    """Erro final de um indivíduo válido, em [0, 1]."""
    return (
        PESO_COLUNAS * (1.0 - s_colunas)
        + PESO_LINHAS * (1.0 - s_linhas)
        + PESO_DADOS * (1.0 - s_dados)
        + PESO_CUSTO * (1.0 - s_custo)
    )


def avaliacao(query_string, aliases_individuo, nomes_tabelas):
    # --- Fase 0: estrutura ----------------------------------------------
    if query_string == "ERROR_INVALID_JOIN" or not USE_REAL_DB or _conn is None:
        return (fitness_estrutural(nomes_tabelas),)

    # --- Fase 1: colunas, sem tocar no banco ----------------------------
    s_colunas = score_colunas(aliases_individuo, COLUNAS_ALVO_SET)
    colunas_comuns = aliases_individuo & COLUNAS_ALVO_SET
    recall = (len(colunas_comuns) / len(COLUNAS_ALVO_SET)) if COLUNAS_ALVO_SET else 0.0

    if recall < RECALL_MINIMO_PARA_EXECUTAR:
        # Schema longe demais: não vale o custo de executar.
        return (combinar(s_colunas, 0.0, 0.0, 0.0),)

    query_limpa = query_string[1:-1] if query_string.startswith("(") else query_string

    # --- Fase 2: EXPLAIN ------------------------------------------------
    try:
        custo, linhas_estimadas = plano_via_explain(query_limpa)
    except Exception as e:
        if _conn is not None:
            _conn.rollback()
        print(f"[EXPLAIN FALHOU] {type(e).__name__}: {e}")
        return (fitness_estrutural(nomes_tabelas),)

    s_custo = score_custo(custo)
    s_linhas = score_linhas(linhas_estimadas, len(df_alvo))

    # --- Fase 3: execução e comparação de conteúdo ----------------------
    try:
        df_banco = pd.read_sql_query(_query_de_comparacao(query_limpa, colunas_comuns), _conn)
    except Exception as e:
        if _conn is not None:
            _conn.rollback()
        print(f"[EXECUÇÃO FALHOU] {type(e).__name__}: {e}")
        return (combinar(s_colunas, s_linhas, 0.0, s_custo),)

    df_csv_amostra = df_alvo
    if len(df_csv_amostra) > LIMITE_LINHAS_COMPARACAO and colunas_comuns:
        df_csv_amostra = (
            df_csv_amostra
            .sort_values(by=sorted(colunas_comuns))
            .head(LIMITE_LINHAS_COMPARACAO)
        )

    s_dados = score_dados(df_banco, df_csv_amostra, colunas_comuns)
    return (combinar(s_colunas, s_linhas, s_dados, s_custo),)


def evaluate_query(individual):
    compilado = toolbox.compile(expr=individual)
    query_string, _tabelas, aliases_individuo = compilado
    nomes_tabelas = tabelas_do_individuo(individual)

    # A chave do cache precisa distinguir inválidos entre si: antes, todos
    # colapsavam em "ERROR_INVALID_JOIN" e compartilhavam a mesma nota.
    if query_string == "ERROR_INVALID_JOIN":
        chave = ("INVALIDO", tuple(sorted(nomes_tabelas)))
    else:
        chave = query_string

    if chave in _cache_fitness:
        return _cache_fitness[chave]

    resultado = avaliacao(query_string, aliases_individuo, nomes_tabelas)
    _cache_fitness[chave] = resultado
    return resultado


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
# Com o fitness antigo (quase tudo em inf) tournsize maior não adiantava —
# o torneio empatava e escolhia ao acaso. Agora há gradiente para explorar.
toolbox.register("select", tools.selTournament, tournsize=4)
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
    melhor_query_string, tabelas, aliases = toolbox.compile(expr=melhor_individuo)

    print("\n" + "=" * 50)
    print(f"MELHOR QUERY ENCONTRADA (fitness = {melhor_individuo.fitness.values[0]:.4f})")
    print("=" * 50)
    print(melhor_query_string)

    faltando = COLUNAS_ALVO_SET - aliases
    sobrando = aliases - COLUNAS_ALVO_SET
    print(f"\nTabelas: {sorted(tabelas)}")
    if faltando:
        print(f"Colunas do alvo ausentes: {sorted(faltando)}")
    if sobrando:
        print(f"Colunas extras projetadas: {sorted(sobrando)}")

    return pop, logbook, hof

if __name__ == "__main__":
    main()