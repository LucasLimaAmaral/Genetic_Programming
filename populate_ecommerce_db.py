#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
populate_ecommerce_db.py
=========================

Popula artificialmente o banco PostgreSQL descrito em `schema_atual.sql`
(usuários, endereços, catálogo, pedidos, pagamentos, envios, reviews,
wishlists, cupons e audit_log), respeitando integridade referencial,
constraints de CHECK e chaves compostas, com volume de mais de 1 milhão
de usuários.

DESIGN / DESEMPENHO
--------------------
- Usa `COPY ... FROM STDIN` (via psycopg2.copy_expert) em vez de INSERT
  linha a linha: é a forma mais rápida de carregar dados em massa no
  PostgreSQL.
- Processa os usuários em lotes (`--chunk-size`, padrão 10.000). Para
  cada lote, gera usuário -> perfil -> endereços -> pedidos -> itens de
  pedido -> pagamentos -> envios -> cupons aplicados -> reviews ->
  wishlists -> audit_log, e envia tudo via COPY, depois faz commit.
  Isso mantém o uso de memória限 constante independente do total de
  usuários (funciona igualmente bem para 1 milhão ou 50 milhões).
- As entidades de catálogo (categorias, fornecedores, produtos,
  variações, cupons) são geradas uma única vez, antes do laço de
  usuários, e mantidas em memória apenas como listas leves de
  (id, preço) — nunca como objetos completos.
- Todos os IDs são gerados manualmente pelo script (sequenciais,
  começando em 1) para que possamos referenciá-los nas FKs sem precisar
  fazer round-trips ao banco. Ao final, as sequences do PostgreSQL são
  realinhadas com `setval` para que o banco continue funcionando
  normalmente depois (novos INSERTs feitos pela aplicação).

REQUISITOS
----------
    pip install psycopg2-binary Faker

USO
---
    # Teste rápido, sem tocar no banco (só mostra contagens):
    python populate_ecommerce_db.py --num-users 5000 --dry-run

    # Carga completa (>1M usuários) no banco `loja`:
    python populate_ecommerce_db.py \\
        --host localhost --port 5432 --dbname loja \\
        --user postgres --password SENHA \\
        --num-users 1100000 --truncate

    # Ajustando volume de catálogo/pedidos:
    python populate_ecommerce_db.py --num-users 1200000 \\
        --num-products 30000 --avg-orders-per-user 2.2 --truncate

O parâmetro --truncate limpa (TRUNCATE ... CASCADE) todas as tabelas
antes de popular — use com cuidado, é destrutivo.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone, date

try:
    import psycopg2
except ImportError:  # pragma: no cover - mensagem amigável em vez de traceback
    print("Este script requer psycopg2-binary. Instale com:\n"
          "    pip install psycopg2-binary\n", file=sys.stderr)
    raise

try:
    from faker import Faker
except ImportError:  # pragma: no cover
    print("Este script requer Faker. Instale com:\n"
          "    pip install Faker\n", file=sys.stderr)
    raise


# ===========================================================================
# Constantes de domínio
# ===========================================================================

UF_BRASIL = [
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA", "MT", "MS",
    "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN", "RS", "RO", "RR", "SC",
    "SP", "SE", "TO",
]

USER_STATUS_WEIGHTS = [("active", 90), ("inactive", 5), ("pending", 3), ("banned", 2)]
ORDER_STATUS_WEIGHTS = [
    ("delivered", 42), ("shipped", 10), ("paid", 14),
    ("pending", 12), ("cancelled", 13), ("refunded", 9),
]
PAYMENT_METHOD_WEIGHTS = [("credit_card", 55), ("pix", 30), ("boleto", 10), ("paypal", 5)]
SHIPMENT_STATUS_POOL = ["preparing", "shipped", "in_transit", "delivered", "returned"]

# taxonomia fixa de categorias (raiz -> subcategorias), para nomes de
# produto plausíveis e uma árvore de categorias com profundidade > 1
CATEGORY_TREE = {
    "Eletrônicos": {
        "Celulares e Smartphones": ["Acessórios para Celular"],
        "Informática": ["Periféricos"],
        "TV e Vídeo": [],
        "Áudio": [],
        "Câmeras": [],
    },
    "Moda": {
        "Roupas Femininas": [],
        "Roupas Masculinas": [],
        "Calçados": [],
        "Bolsas e Acessórios": [],
    },
    "Casa e Decoração": {
        "Móveis": [],
        "Cama, Mesa e Banho": [],
        "Iluminação": [],
        "Utensílios de Cozinha": [],
    },
    "Esporte e Lazer": {
        "Fitness": [],
        "Ciclismo": [],
        "Camping e Trilha": [],
    },
    "Beleza e Cuidados Pessoais": {
        "Perfumaria": [],
        "Maquiagem": [],
        "Cuidados com a Pele": [],
    },
    "Livros": {
        "Ficção": [],
        "Não Ficção": [],
        "Infantil": [],
    },
    "Brinquedos e Jogos": {
        "Jogos de Tabuleiro": [],
        "Bonecos e Bonecas": [],
    },
    "Alimentos e Bebidas": {
        "Mercearia": [],
        "Bebidas": [],
    },
    "Automotivo": {
        "Acessórios Automotivos": [],
        "Som Automotivo": [],
    },
    "Pet Shop": {
        "Cães": [],
        "Gatos": [],
    },
}

PRODUCT_ADJECTIVES = [
    "Premium", "Pro", "Max", "Plus", "Ultra", "Compacto", "Clássico",
    "Moderno", "Essencial", "Deluxe", "Slim", "Turbo", "Eco", "Smart",
]

SIZE_POOL = ["PP", "P", "M", "G", "GG", "36", "37", "38", "39", "40", "41", "42", "Único"]
COLOR_POOL = [
    "Preto", "Branco", "Cinza", "Azul", "Vermelho", "Verde", "Amarelo",
    "Rosa", "Bege", "Marrom", "Prata", "Dourado",
]

SUPPLIER_COUNTRY_WEIGHTS = [
    ("BR", 55), ("China", 18), ("Estados Unidos", 10), ("Alemanha", 6),
    ("Vietnã", 5), ("Índia", 3), ("México", 3),
]

AUDIT_ENTITY_ACTIONS = {
    "user": ["create", "update", "login"],
    "order": ["create", "update"],
    "review": ["create"],
    "product": ["view"],
}


# ===========================================================================
# Utilidades genéricas
# ===========================================================================

def slugify(text: str) -> str:
    """Converte texto acentuado em slug ascii-lower-hifenizado."""
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    ascii_text = ascii_text.lower().strip()
    out = []
    prev_dash = False
    for ch in ascii_text:
        if ch.isalnum():
            out.append(ch)
            prev_dash = False
        elif not prev_dash:
            out.append("-")
            prev_dash = True
    return "".join(out).strip("-")


def weighted_choice(pairs):
    """pairs: lista de (valor, peso). Retorna um valor sorteado."""
    values = [p[0] for p in pairs]
    weights = [p[1] for p in pairs]
    return random.choices(values, weights=weights, k=1)[0]


def random_datetime_between(start: datetime, end: datetime) -> datetime:
    if end <= start:
        return start
    delta = end - start
    seconds = random.uniform(0, delta.total_seconds())
    return start + timedelta(seconds=seconds)


def csv_field(value):
    """Normaliza um valor Python para o formato esperado pelo COPY CSV."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S%z")
    if isinstance(value, date):
        return value.isoformat()
    return value


# ===========================================================================
# Camada de carga (COPY em lote / dry-run)
# ===========================================================================

class Loader:
    """Encapsula o envio de linhas para o Postgres via COPY, ou apenas
    conta as linhas quando em modo --dry-run (não abre conexão real)."""

    def __init__(self, conn, dry_run: bool = False):
        self.conn = conn
        self.dry_run = dry_run
        self.counts: dict[str, int] = {}

    def copy(self, table: str, columns: list[str], rows: list[tuple]) -> None:
        if not rows:
            return
        self.counts[table] = self.counts.get(table, 0) + len(rows)
        if self.dry_run:
            return
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        for row in rows:
            writer.writerow([csv_field(v) for v in row])
        buf.seek(0)
        col_list = ", ".join(columns)
        sql = f"COPY public.{table} ({col_list}) FROM STDIN WITH (FORMAT csv)"
        with self.conn.cursor() as cur:
            cur.copy_expert(sql, buf)

    def commit(self) -> None:
        if not self.dry_run:
            self.conn.commit()

    def execute(self, sql: str, params=None) -> None:
        if self.dry_run:
            return
        with self.conn.cursor() as cur:
            cur.execute(sql, params)

    def print_summary(self) -> None:
        print("\nResumo de linhas geradas:")
        total = 0
        for table, n in sorted(self.counts.items()):
            print(f"  {table:<28} {n:>12,}".replace(",", "."))
            total += n
        print(f"  {'TOTAL':<28} {total:>12,}".replace(",", "."))


# ===========================================================================
# Geração das entidades de catálogo (executa uma única vez)
# ===========================================================================

def gen_categories(loader: Loader):
    """Cria a árvore de categorias e devolve a lista de category_id
    "folha" (usadas depois para associar produtos)."""
    rows = []
    leaf_ids = []
    next_id = [1]

    def add(name, parent_id, depth):
        cid = next_id[0]
        next_id[0] += 1
        slug = f"{slugify(name)}-{cid}"
        rows.append((cid, parent_id, name, slug, depth))
        return cid

    for root_name, subtree in CATEGORY_TREE.items():
        root_id = add(root_name, None, 0)
        if not subtree:
            leaf_ids.append(root_id)
        for sub_name, subsub_list in subtree.items():
            sub_id = add(sub_name, root_id, 1)
            if not subsub_list:
                leaf_ids.append(sub_id)
            for subsub_name in subsub_list:
                subsub_id = add(subsub_name, sub_id, 2)
                leaf_ids.append(subsub_id)

    loader.copy(
        "categories",
        ["category_id", "parent_id", "name", "slug", "depth"],
        rows,
    )
    loader.commit()
    return leaf_ids


def gen_suppliers(loader: Loader, fake: Faker, num_suppliers: int):
    rows = []
    for supplier_id in range(1, num_suppliers + 1):
        company = fake.company()
        domain = slugify(company)[:20] or f"empresa{supplier_id}"
        rows.append((
            supplier_id,
            company,
            f"contato@{domain}.com.br",
            weighted_choice(SUPPLIER_COUNTRY_WEIGHTS),
            round(random.uniform(1.5, 5.0), 1),
        ))
    loader.copy(
        "suppliers",
        ["supplier_id", "company_name", "contact_email", "country", "rating"],
        rows,
    )
    loader.commit()
    return num_suppliers


def gen_products_and_variants(loader: Loader, fake: Faker, num_products: int,
                               leaf_category_ids: list[int], num_suppliers: int):
    """Gera products, product_suppliers e product_variants.

    Retorna (variant_pool, product_count, variant_count), onde
    variant_pool é uma lista leve de (variant_id, product_id, price_efetivo)
    usada depois para sortear itens de pedido sem precisar guardar o
    produto inteiro em memória.
    """
    product_rows = []
    supplier_link_rows = []
    variant_rows = []
    variant_pool = []  # (variant_id, product_id, preco_efetivo)

    variant_id_counter = 1

    for product_id in range(1, num_products + 1):
        category_id = random.choice(leaf_category_ids)
        adjective = random.choice(PRODUCT_ADJECTIVES)
        base_noun = fake.word().capitalize()
        model_code = f"{random.randint(100, 9999)}"
        name = f"{base_noun} {adjective} {model_code}"[:200]
        base_price = round(random.uniform(15.0, 4500.0), 2)
        attributes = {
            "peso_kg": round(random.uniform(0.05, 25.0), 2),
            "garantia_meses": random.choice([0, 3, 6, 12, 24]),
            "origem": random.choice(["Nacional", "Importado"]),
        }
        is_active = random.random() > 0.06  # ~6% de produtos inativos/descontinuados
        created_at = random_datetime_between(
            datetime(2019, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 9, 1, tzinfo=timezone.utc),
        )
        product_rows.append((
            product_id, category_id, f"SKU-{product_id:07d}", name,
            fake.sentence(nb_words=18), base_price, attributes, is_active,
            created_at,
        ))

        # 1 a 3 fornecedores por produto
        n_suppliers = random.randint(1, min(3, num_suppliers))
        for supplier_id in random.sample(range(1, num_suppliers + 1), n_suppliers):
            supply_price = round(base_price * random.uniform(0.35, 0.75), 2)
            supplier_link_rows.append((
                product_id, supplier_id, supply_price, random.randint(2, 45),
            ))

        # 1 a 5 variações por produto
        n_variants = random.randint(1, 5)
        combos_used = set()
        for _ in range(n_variants):
            size = random.choice(SIZE_POOL)
            color = random.choice(COLOR_POOL)
            if (size, color) in combos_used:
                continue
            combos_used.add((size, color))
            price_delta = round(random.uniform(-15.0, 80.0), 2)
            stock_qty = random.randint(0, 500)
            variant_rows.append((
                variant_id_counter, product_id,
                f"VAR-{variant_id_counter:08d}", size, color, price_delta,
                stock_qty,
            ))
            effective_price = max(round(base_price + price_delta, 2), 1.0)
            variant_pool.append((variant_id_counter, product_id, effective_price))
            variant_id_counter += 1

        # flush incremental a cada 5.000 produtos para limitar memória/latência
        if product_id % 5000 == 0 or product_id == num_products:
            loader.copy(
                "products",
                ["product_id", "category_id", "sku", "name", "description",
                 "base_price", "attributes", "is_active", "created_at"],
                product_rows,
            )
            loader.copy(
                "product_suppliers",
                ["product_id", "supplier_id", "supply_price", "lead_time_days"],
                supplier_link_rows,
            )
            loader.copy(
                "product_variants",
                ["variant_id", "product_id", "variant_sku", "size", "color",
                 "price_delta", "stock_qty"],
                variant_rows,
            )
            loader.commit()
            product_rows.clear()
            supplier_link_rows.clear()
            variant_rows.clear()

    return variant_pool, num_products, variant_id_counter - 1


def gen_coupons(loader: Loader, num_coupons: int):
    rows = []
    coupon_pool = []  # (coupon_id, discount_pct, valid_from, valid_until)
    used_codes = set()
    for coupon_id in range(1, num_coupons + 1):
        while True:
            code = f"PROMO{random.randint(1000, 99999)}"
            if code not in used_codes:
                used_codes.add(code)
                break
        valid_from = date(2022, 1, 1) + timedelta(days=random.randint(0, 1600))
        valid_until = valid_from + timedelta(days=random.randint(15, 180))
        discount_pct = round(random.uniform(5, 60), 2)
        max_uses = random.choice([None, 50, 100, 500, 1000, 5000])
        rows.append((coupon_id, code, discount_pct, valid_from, valid_until, max_uses))
        coupon_pool.append((coupon_id, discount_pct, valid_from, valid_until))
    loader.copy(
        "coupons",
        ["coupon_id", "code", "discount_pct", "valid_from", "valid_until", "max_uses"],
        rows,
    )
    loader.commit()
    return coupon_pool


# ===========================================================================
# Geração de usuários e tudo que depende de usuário (por lote / chunk)
# ===========================================================================

def make_password_hash(seed_value: int) -> str:
    """Gera uma string com "cara" de hash bcrypt, apenas para preencher a
    coluna NOT NULL — não é um hash real e não deve ser usado como tal."""
    return f"$2b$12$fake{seed_value:016x}fakefakehashvalue"[:60]


def choose_num_orders() -> int:
    # ~22% dos usuários nunca compraram; o restante segue uma distribuição
    # decrescente até no máximo 12 pedidos.
    if random.random() < 0.22:
        return 0
    return min(int(random.expovariate(1 / 2.2)) + 1, 12)


def process_user_chunk(loader: Loader, fake: Faker, args, id_state, catalog):
    """Gera um lote de usuários e todas as entidades dependentes deles,
    e envia tudo ao banco via COPY. `id_state` guarda os contadores de
    PK entre chamadas (dict mutável); `catalog` traz o pool de variantes,
    produtos, categorias e cupons já gerados."""

    users_rows = []
    profiles_rows = []
    addresses_rows = []
    orders_rows = []
    order_items_rows = []
    payments_rows = []
    shipments_rows = []
    order_coupons_rows = []
    reviews_rows = []
    wishlists_rows = []
    wishlist_items_rows = []
    audit_rows = []

    variant_pool = catalog["variant_pool"]
    num_products = catalog["num_products"]
    coupon_pool = catalog["coupon_pool"]
    now = datetime.now(timezone.utc)

    for _ in range(args.this_chunk_size):
        user_id = id_state["user_id"]
        id_state["user_id"] += 1

        full_name = fake.name()
        email_local = slugify(full_name)[:40] or "usuario"
        email = f"{email_local}.{user_id}@{random.choice(['exemplo.com', 'mail.com', 'webmail.com'])}"
        status = weighted_choice(USER_STATUS_WEIGHTS)
        created_at = random_datetime_between(
            datetime(2021, 1, 1, tzinfo=timezone.utc), now,
        )
        updated_at = random_datetime_between(created_at, now)

        users_rows.append((
            user_id, full_name, email, make_password_hash(user_id), status,
            created_at, updated_at,
        ))

        # --- perfil (cobre ~95% dos usuários) ---------------------------
        if random.random() < 0.95:
            birth_date = fake.date_of_birth(minimum_age=18, maximum_age=85)
            preferences = {
                "newsletter": random.random() < 0.5,
                "tema": random.choice(["claro", "escuro"]),
            }
            profiles_rows.append((
                user_id, birth_date, fake.msisdn()[:20], fake.image_url(),
                preferences, random.randint(0, 5000),
            ))

        # --- endereços (1 a 3, um deles default) -------------------------
        first_address_id = id_state["address_id"]
        n_addresses = random.randint(1, 3)
        default_idx = random.randrange(n_addresses)
        for i in range(n_addresses):
            address_id = id_state["address_id"]
            id_state["address_id"] += 1
            addresses_rows.append((
                address_id, user_id,
                random.choice(["home", "work", "other"]),
                fake.street_name(), str(random.randint(1, 2500)),
                fake.city(), random.choice(UF_BRASIL),
                fake.postcode(), "BR", i == default_idx,
                random_datetime_between(created_at, now),
            ))
        last_address_id = id_state["address_id"] - 1

        # --- pedidos + tudo que depende de pedido ------------------------
        n_orders = choose_num_orders()
        purchased_products_for_user = set()
        for _ in range(n_orders):
            order_id = id_state["order_id"]
            id_state["order_id"] += 1

            order_status = weighted_choice(ORDER_STATUS_WEIGHTS)
            order_created = random_datetime_between(created_at, now)
            order_updated = random_datetime_between(order_created, now)
            address_id = (
                None if random.random() < 0.02
                else random.randint(first_address_id, last_address_id)
            )

            n_items = random.randint(1, 5)
            order_total = 0.0
            for item_seq in range(1, n_items + 1):
                variant_id, product_id, price = random.choice(variant_pool)
                quantity = random.randint(1, 4)
                unit_price = round(price * random.uniform(0.95, 1.05), 2)
                order_items_rows.append((
                    order_id, item_seq, variant_id, quantity, unit_price,
                ))
                order_total += quantity * unit_price
                purchased_products_for_user.add(product_id)

            order_total = round(order_total, 2)
            orders_rows.append((
                order_id, user_id, address_id, order_status, order_total,
                order_created, order_updated,
            ))

            # pagamento
            if order_status == "cancelled":
                pay_status = random.choice(["declined", "refunded"])
            elif order_status == "refunded":
                pay_status = "refunded"
            elif order_status == "pending":
                pay_status = random.choice(["processing", "declined"])
            else:
                pay_status = "approved"
            payment_id = id_state["payment_id"]
            id_state["payment_id"] += 1
            processed_at = (
                None if pay_status == "processing"
                else random_datetime_between(order_created, order_updated + timedelta(minutes=1))
            )
            payments_rows.append((
                payment_id, order_id, weighted_choice(PAYMENT_METHOD_WEIGHTS),
                order_total, pay_status, processed_at,
            ))

            # envio (apenas para pedidos que avançaram além de "paid")
            if order_status in ("shipped", "delivered", "refunded"):
                shipped_at = random_datetime_between(order_created, order_updated)
                delivered_at = (
                    random_datetime_between(shipped_at, order_updated)
                    if order_status == "delivered" else None
                )
                ship_status = (
                    "delivered" if order_status == "delivered"
                    else "returned" if order_status == "refunded"
                    else random.choice(["shipped", "in_transit"])
                )
                shipments_rows.append((
                    order_id, fake.company()[:60], fake.bothify("BR##########?").upper(),
                    shipped_at, delivered_at, ship_status,
                ))

            # cupom aplicado (~15% dos pedidos, se houver cupom válido na data)
            if coupon_pool and random.random() < 0.15:
                coupon_id, discount_pct, valid_from, valid_until = random.choice(coupon_pool)
                order_date = order_created.date()
                if valid_from <= order_date <= valid_until:
                    applied_discount = round(order_total * float(discount_pct) / 100, 2)
                    order_coupons_rows.append((order_id, coupon_id, applied_discount))

            # log de auditoria da criação do pedido
            if random.random() < 0.3:
                audit_rows.append((
                    user_id, "order", order_id, "create",
                    {"status": order_status, "total_amount": order_total},
                    order_created,
                ))

        # --- reviews (produtos comprados, sem duplicar por usuário) ------
        for product_id in purchased_products_for_user:
            if random.random() < 0.3:
                review_created = random_datetime_between(created_at, now)
                reviews_rows.append((
                    id_state["review_id"], product_id, user_id,
                    random.randint(1, 5), fake.sentence(nb_words=12),
                    review_created,
                ))
                id_state["review_id"] += 1

        # --- wishlist (0 a 2 por usuário, ~35% de chance de ter alguma) ---
        if random.random() < 0.35:
            n_wishlists = random.randint(1, 2)
            for w in range(n_wishlists):
                wishlist_id = id_state["wishlist_id"]
                id_state["wishlist_id"] += 1
                wishlists_rows.append((
                    wishlist_id, user_id,
                    "Favoritos" if w == 0 else fake.word().capitalize(),
                    random_datetime_between(created_at, now),
                ))
                products_in_wishlist = set()
                for _ in range(random.randint(1, 8)):
                    product_id = random.randint(1, num_products)
                    if product_id in products_in_wishlist:
                        continue
                    products_in_wishlist.add(product_id)
                    wishlist_items_rows.append((
                        wishlist_id, product_id,
                        random_datetime_between(created_at, now),
                    ))

        # --- audit_log genérico de conta ---------------------------------
        if random.random() < 0.4:
            audit_rows.append((
                user_id, "user", user_id, random.choice(AUDIT_ENTITY_ACTIONS["user"]),
                {"status": status}, random_datetime_between(created_at, now),
            ))

    # ---- grava tudo do lote ---------------------------------------------
    loader.copy("users",
                ["user_id", "full_name", "email", "password_hash", "status",
                 "created_at", "updated_at"], users_rows)
    loader.copy("user_profiles",
                ["user_id", "birth_date", "phone", "avatar_url", "preferences",
                 "loyalty_points"], profiles_rows)
    loader.copy("addresses",
                ["address_id", "user_id", "label", "street", "number", "city",
                 "state", "zip_code", "country", "is_default", "created_at"],
                addresses_rows)
    loader.copy("orders",
                ["order_id", "user_id", "address_id", "status", "total_amount",
                 "created_at", "updated_at"], orders_rows)
    loader.copy("order_items",
                ["order_id", "item_seq", "variant_id", "quantity", "unit_price"],
                order_items_rows)
    loader.copy("payments",
                ["payment_id", "order_id", "method", "amount", "status",
                 "processed_at"], payments_rows)
    loader.copy("shipments",
                ["order_id", "carrier", "tracking_code", "shipped_at",
                 "delivered_at", "status"], shipments_rows)
    loader.copy("order_coupons",
                ["order_id", "coupon_id", "applied_discount"], order_coupons_rows)
    loader.copy("reviews",
                ["review_id", "product_id", "user_id", "rating", "comment",
                 "created_at"], reviews_rows)
    loader.copy("wishlists",
                ["wishlist_id", "user_id", "name", "created_at"], wishlists_rows)
    loader.copy("wishlist_items",
                ["wishlist_id", "product_id", "added_at"], wishlist_items_rows)
    loader.copy("audit_log",
                ["user_id", "entity_type", "entity_id", "action", "payload",
                 "created_at"], audit_rows)
    loader.commit()


# ===========================================================================
# Realinhamento de sequences / refresh da materialized view
# ===========================================================================

SEQUENCES = [
    ("users", "user_id", "users_user_id_seq"),
    ("addresses", "address_id", "addresses_address_id_seq"),
    ("categories", "category_id", "categories_category_id_seq"),
    ("suppliers", "supplier_id", "suppliers_supplier_id_seq"),
    ("products", "product_id", "products_product_id_seq"),
    ("product_variants", "variant_id", "product_variants_variant_id_seq"),
    ("coupons", "coupon_id", "coupons_coupon_id_seq"),
    ("orders", "order_id", "orders_order_id_seq"),
    ("payments", "payment_id", "payments_payment_id_seq"),
    ("reviews", "review_id", "reviews_review_id_seq"),
    ("wishlists", "wishlist_id", "wishlists_wishlist_id_seq"),
    ("audit_log", "log_id", "audit_log_log_id_seq"),
]


def fix_sequences(loader: Loader):
    for table, pk_col, seq_name in SEQUENCES:
        loader.execute(
            f"SELECT setval(%s, COALESCE((SELECT MAX({pk_col}) FROM public.{table}), 1), "
            f"(SELECT MAX({pk_col}) FROM public.{table}) IS NOT NULL)",
            (seq_name,),
        )
    loader.commit()


def refresh_materialized_view(loader: Loader):
    loader.execute("REFRESH MATERIALIZED VIEW public.mv_product_sales_summary")
    loader.commit()


def truncate_all(loader: Loader):
    tables = [
        "audit_log", "wishlist_items", "wishlists", "reviews", "order_coupons",
        "shipments", "payments", "order_items", "orders", "addresses",
        "user_profiles", "users", "product_variants", "product_suppliers",
        "products", "coupons", "suppliers", "categories",
    ]
    loader.execute("TRUNCATE TABLE " + ", ".join(f"public.{t}" for t in tables) + " RESTART IDENTITY CASCADE")
    loader.commit()


# ===========================================================================
# CLI / orquestração
# ===========================================================================

def parse_args():
    p = argparse.ArgumentParser(
        description="Popula artificialmente o banco de e-commerce com >1M usuários.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    conn_group = p.add_argument_group("conexão com o PostgreSQL")
    conn_group.add_argument("--host", default="localhost")
    conn_group.add_argument("--port", default=5432, type=int)
    conn_group.add_argument("--dbname", default="postgres")
    conn_group.add_argument("--user", default="postgres")
    conn_group.add_argument("--password", default="")
    conn_group.add_argument("--allow-gssapi", action="store_true",
                             help="não desabilita a negociação GSSAPI/SSPI na conexão "
                                  "(por padrão ela é desabilitada para evitar um bug do "
                                  "psycopg2 no Windows com usuários com acento no nome; "
                                  "use esta flag se seu ambiente exige Kerberos/GSSAPI)")

    vol_group = p.add_argument_group("volume de dados")
    vol_group.add_argument("--num-users", type=int, default=1_100_000,
                            help="quantidade total de usuários a gerar")
    vol_group.add_argument("--num-products", type=int, default=25_000)
    vol_group.add_argument("--num-suppliers", type=int, default=250)
    vol_group.add_argument("--num-coupons", type=int, default=400)
    vol_group.add_argument("--chunk-size", type=int, default=10_000,
                            help="usuários processados por lote/commit")

    misc_group = p.add_argument_group("outros")
    misc_group.add_argument("--seed", type=int, default=42)
    misc_group.add_argument("--truncate", action="store_true",
                             help="limpa todas as tabelas antes de popular (DESTRUTIVO)")
    misc_group.add_argument("--dry-run", action="store_true",
                             help="não conecta ao banco; apenas gera os dados em memória e mostra as contagens")
    misc_group.add_argument("--skip-refresh-mv", action="store_true",
                             help="não executa REFRESH MATERIALIZED VIEW ao final")
    return p.parse_args()


def main():
    args = parse_args()
    random.seed(args.seed)
    fake = Faker("pt_BR")
    Faker.seed(args.seed)

    conn = None
    if not args.dry_run:
        connect_kwargs = dict(
            host=args.host, port=args.port, dbname=args.dbname,
            user=args.user, password=args.password,
        )
        if not args.allow_gssapi:
            # Evita um bug conhecido do psycopg2/libpq no Windows: quando o
            # nome do usuário do sistema operacional tem acentos (ex.:
            # "João"), a negociação GSSAPI/SSPI quebra com
            # UnicodeDecodeError ao tentar ler esse nome como UTF-8.
            # Desabilitar GSSAPI é seguro para conexões locais/comuns.
            connect_kwargs["gssencmode"] = "disable"
        try:
            conn = psycopg2.connect(**connect_kwargs)
        except psycopg2.OperationalError as exc:
            if "gssencmode" in str(exc).lower() and not args.allow_gssapi:
                # libpq antigo, sem suporte a esse parâmetro: tenta de novo sem ele
                connect_kwargs.pop("gssencmode", None)
                conn = psycopg2.connect(**connect_kwargs)
            else:
                raise
        conn.autocommit = False

    loader = Loader(conn, dry_run=args.dry_run)

    t0 = time.time()
    try:
        if args.truncate:
            print("Truncando tabelas existentes...")
            truncate_all(loader)

        print("Gerando categorias...")
        leaf_category_ids = gen_categories(loader)

        print(f"Gerando {args.num_suppliers} fornecedores...")
        gen_suppliers(loader, fake, args.num_suppliers)

        print(f"Gerando {args.num_products} produtos (+ variações e fornecedores)...")
        variant_pool, num_products, num_variants = gen_products_and_variants(
            loader, fake, args.num_products, leaf_category_ids, args.num_suppliers,
        )
        print(f"  -> {num_variants} variações geradas.")

        print(f"Gerando {args.num_coupons} cupons...")
        coupon_pool = gen_coupons(loader, args.num_coupons)

        catalog = {
            "variant_pool": variant_pool,
            "num_products": num_products,
            "coupon_pool": coupon_pool,
        }

        id_state = {
            "user_id": 1, "address_id": 1, "order_id": 1, "payment_id": 1,
            "review_id": 1, "wishlist_id": 1,
        }

        remaining = args.num_users
        chunk_idx = 0
        while remaining > 0:
            this_chunk = min(args.chunk_size, remaining)
            args.this_chunk_size = this_chunk
            process_user_chunk(loader, fake, args, id_state, catalog)
            remaining -= this_chunk
            chunk_idx += 1
            done = args.num_users - remaining
            elapsed = time.time() - t0
            rate = done / elapsed if elapsed > 0 else 0
            print(f"  usuários: {done:,}/{args.num_users:,} "
                  f"({rate:,.0f}/s, {elapsed:,.0f}s decorridos)".replace(",", "."))

        print("Realinhando sequences...")
        fix_sequences(loader)

        if not args.skip_refresh_mv:
            print("Atualizando materialized view mv_product_sales_summary...")
            refresh_materialized_view(loader)

    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if conn is not None:
            conn.close()

    loader.print_summary()
    print(f"\nConcluído em {time.time() - t0:,.1f} segundos.".replace(",", "."))


if __name__ == "__main__":
    main()
