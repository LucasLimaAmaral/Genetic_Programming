#!/usr/bin/env python3
"""
generate_data.py
=================
Popula o schema de e-commerce (users, products, orders, ...) com dados
sinteticos em larga escala, respeitando todas as FKs e UNIQUE constraints
do script SQL do benchmark.

Uso tipico:

    pip install psycopg2-binary Faker --break-system-packages

    # teste rapido com 1% do volume alvo (recomendado antes do run completo)
    python3 generate_data.py --dsn "postgresql://user:pass@localhost:5432/tcc_bench" --scale 0.01

    # geracao completa (~1M linhas nas tabelas grandes)
    python3 generate_data.py --dsn "postgresql://user:pass@localhost:5432/tcc_bench" --scale 1.0

Estrategia de performance:
    - Cada tabela e gerada em lotes (BATCH_SIZE linhas) e carregada via
      COPY FROM STDIN (cursor.copy_expert), que e ordens de magnitude mais
      rapido que INSERT linha a linha.
    - Faker e usado com moderacao (nomes, emails, ruas); a maior parte dos
      campos numericos/categoricos usa random puro, que e muito mais rapido.
    - IDs sao gerados em Python de forma sequencial e previsivel, entao as
      FKs sao simples de montar sem precisar consultar o banco a cada linha.
    - As tabelas sao carregadas na ordem de dependencia das FKs.

Ajuste as contagens em TARGET_ROWS conforme a necessidade do seu
experimento de GP (linhas maiores = planos de execucao mais variados,
mas tambem mais tempo de carga).
"""

import argparse
import io
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import psycopg2

try:
    from faker import Faker
except ImportError:
    print("Faker nao encontrado. Rode: pip install Faker --break-system-packages")
    sys.exit(1)

fake = Faker("pt_BR")
Faker.seed(42)
random.seed(42)

BATCH_SIZE = 50_000

# Volumes alvo com scale=1.0. Ajuste livremente.
TARGET_ROWS = {
    "users": 1_000_000,
    "addresses_per_user_max": 2,      # gera 1 ou 2 por usuario
    "categories": 300,
    "suppliers": 2_000,
    "products": 500_000,
    "variants_per_product_max": 3,    # gera 1 a 3 por produto
    "product_suppliers_per_product_max": 3,
    "coupons": 1_000,
    "orders": 1_000_000,
    "items_per_order_max": 5,         # gera 1 a 5 por pedido
    "order_coupon_rate": 0.15,        # 15% dos pedidos usam cupom
    "shipment_rate": 0.90,            # 90% dos pedidos tem envio
    "reviews": 800_000,
    "wishlists": 400_000,
    "items_per_wishlist_max": 6,
    "audit_log": 2_000_000,
}

CATEGORY_NAMES = [
    "Eletronicos", "Informatica", "Celulares", "Moda Masculina", "Moda Feminina",
    "Calcados", "Casa e Decoracao", "Moveis", "Eletrodomesticos", "Esporte e Lazer",
    "Livros", "Papelaria", "Brinquedos", "Bebe", "Beleza e Perfumaria",
    "Saude", "Automotivo", "Ferramentas", "Pet Shop", "Alimentos e Bebidas",
    "Games", "Musica e Instrumentos", "Jardim", "Relogios", "Joias e Bijuterias",
]

PRODUCT_ADJECTIVES = ["Premium", "Basico", "Pro", "Compacto", "Ultra", "Classico", "Slim", "Max"]
COLORS = ["Preto", "Branco", "Azul", "Vermelho", "Cinza", "Verde", "Rosa", "Amarelo", None]
SIZES = ["PP", "P", "M", "G", "GG", None]
ORDER_STATUSES = ["pending", "paid", "shipped", "delivered", "cancelled"]
PAYMENT_METHODS = ["credit_card", "pix", "boleto", "paypal"]
PAYMENT_STATUSES = ["processing", "approved", "declined", "refunded"]
SHIPMENT_STATUSES = ["preparing", "shipped", "in_transit", "delivered", "returned"]
AUDIT_ENTITIES = ["orders", "products", "users", "payments", "reviews"]
AUDIT_ACTIONS = ["INSERT", "UPDATE", "DELETE"]


def parse_args():
    p = argparse.ArgumentParser(description="Gera dados sinteticos para o schema de benchmark.")
    p.add_argument("--dsn", required=True, help="DSN de conexao, ex: postgresql://user:pass@host:5432/dbname")
    p.add_argument("--scale", type=float, default=1.0, help="Fator de escala aplicado a TARGET_ROWS (ex: 0.01 para 1%%)")
    p.add_argument("--truncate", action="store_true", help="Executa TRUNCATE ... CASCADE em todas as tabelas antes de gerar")
    return p.parse_args()


def scaled(n, scale):
    return max(1, int(n * scale))


def copy_batch(cur, table, columns, rows):
    """Carrega um lote de linhas via COPY FROM STDIN (rapido para milhoes de linhas)."""
    buf = io.StringIO()
    for row in rows:
        buf.write("\t".join(to_csv_field(v) for v in row) + "\n")
    buf.seek(0)
    cur.copy_expert(
        f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT text, NULL '\\N')",
        buf,
    )


def to_csv_field(v):
    if v is None:
        return "\\N"
    if isinstance(v, bool):
        return "t" if v else "f"
    if isinstance(v, str):
        return v.replace("\\", "\\\\").replace("\t", " ").replace("\n", " ")
    return str(v)


def random_datetime(days_back=1500):
    return datetime.now(timezone.utc) - timedelta(
        days=random.randint(0, days_back),
        seconds=random.randint(0, 86400),
    )


def gen_users(cur, n):
    print(f"-> users: {n:,}")
    cols = ["user_id", "full_name", "email", "password_hash", "status", "created_at", "updated_at"]
    batch = []
    for uid in range(1, n + 1):
        created = random_datetime()
        batch.append((
            uid,
            fake.name(),
            f"user{uid}@{fake.free_email_domain()}",
            fake.sha256(),
            random.choices(["active", "inactive", "banned"], weights=[92, 6, 2])[0],
            created,
            created,
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "users", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "users", cols, batch)


def gen_user_profiles(cur, n):
    print(f"-> user_profiles: {n:,}")
    cols = ["user_id", "birth_date", "phone", "avatar_url", "preferences", "loyalty_points"]
    batch = []
    for uid in range(1, n + 1):
        if random.random() < 0.85:  # nem todo usuario tem profile
            batch.append((
                uid,
                fake.date_of_birth(minimum_age=16, maximum_age=80).isoformat(),
                fake.msisdn()[:20],
                f"https://cdn.example.com/avatars/{uid}.jpg",
                '{"newsletter": %s}' % random.choice(["true", "false"]),
                random.randint(0, 5000),
            ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "user_profiles", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "user_profiles", cols, batch)


def gen_addresses(cur, n_users, max_per_user):
    print(f"-> addresses: ate {n_users * max_per_user:,}")
    cols = ["address_id", "user_id", "label", "street", "number", "city", "state", "zip_code", "country", "is_default", "created_at"]
    batch = []
    aid = 1
    address_map = {}  # user_id -> lista de address_id (usado depois em orders)
    for uid in range(1, n_users + 1):
        n_addr = random.randint(1, max_per_user)
        ids = []
        for i in range(n_addr):
            batch.append((
                aid,
                uid,
                random.choice(["home", "work", "other"]),
                fake.street_name(),
                str(random.randint(1, 9999)),
                fake.city(),
                fake.estado_sigla(),
                fake.postcode(),
                "BR",
                i == 0,
                random_datetime(),
            ))
            ids.append(aid)
            aid += 1
        address_map[uid] = ids
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "addresses", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "addresses", cols, batch)
    return address_map


def gen_categories(cur, n):
    print(f"-> categories: {n:,}")
    cols = ["category_id", "parent_id", "name", "slug", "depth"]
    batch = []
    roots = min(len(CATEGORY_NAMES), n)
    cid = 1
    root_ids = []
    for i in range(roots):
        name = CATEGORY_NAMES[i]
        batch.append((cid, None, name, f"{fake.slug()}-{cid}", 0))
        root_ids.append(cid)
        cid += 1
    while cid <= n:
        parent = random.choice(root_ids)
        name = f"{random.choice(CATEGORY_NAMES)} {random.choice(PRODUCT_ADJECTIVES)}"
        batch.append((cid, parent, name, f"{fake.slug()}-{cid}", 1))
        cid += 1
    copy_batch(cur, "categories", cols, batch)
    return n


def gen_suppliers(cur, n):
    print(f"-> suppliers: {n:,}")
    cols = ["supplier_id", "company_name", "contact_email", "country", "rating"]
    batch = []
    for sid in range(1, n + 1):
        batch.append((
            sid,
            fake.company(),
            fake.company_email(),
            random.choice(["BR", "CN", "US", "DE", "IN"]),
            round(random.uniform(2.0, 5.0), 1),
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "suppliers", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "suppliers", cols, batch)


def gen_products(cur, n, n_categories):
    print(f"-> products: {n:,}")
    cols = ["product_id", "category_id", "sku", "name", "description", "base_price", "attributes", "is_active", "created_at"]
    batch = []
    for pid in range(1, n + 1):
        batch.append((
            pid,
            random.randint(1, n_categories),
            f"SKU-{pid:08d}",
            f"{random.choice(PRODUCT_ADJECTIVES)} {fake.word().capitalize()} {random.randint(1, 999)}",
            fake.sentence(nb_words=12),
            round(random.uniform(10.0, 3000.0), 2),
            '{"weight_kg": %.2f}' % random.uniform(0.1, 20.0),
            random.random() < 0.95,
            random_datetime(),
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "products", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "products", cols, batch)


def gen_product_variants(cur, n_products, max_variants):
    print(f"-> product_variants: ate {n_products * max_variants:,}")
    cols = ["variant_id", "product_id", "variant_sku", "size", "color", "price_delta", "stock_qty"]
    batch = []
    vid = 1
    for pid in range(1, n_products + 1):
        n_var = random.randint(1, max_variants)
        for _ in range(n_var):
            batch.append((
                vid,
                pid,
                f"VAR-{vid:09d}",
                random.choice(SIZES),
                random.choice(COLORS),
                round(random.uniform(-20.0, 50.0), 2),
                random.randint(0, 500),
            ))
            vid += 1
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "product_variants", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "product_variants", cols, batch)
    return vid - 1  # total de variantes geradas


def gen_product_suppliers(cur, n_products, n_suppliers, max_per_product):
    print(f"-> product_suppliers: ate {n_products * max_per_product:,}")
    cols = ["product_id", "supplier_id", "supply_price", "lead_time_days"]
    batch = []
    for pid in range(1, n_products + 1):
        n_sup = random.randint(1, max_per_product)
        chosen = random.sample(range(1, n_suppliers + 1), min(n_sup, n_suppliers))
        for sid in chosen:
            batch.append((
                pid,
                sid,
                round(random.uniform(5.0, 2000.0), 2),
                random.randint(1, 45),
            ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "product_suppliers", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "product_suppliers", cols, batch)


def gen_coupons(cur, n):
    print(f"-> coupons: {n:,}")
    cols = ["coupon_id", "code", "discount_pct", "valid_from", "valid_until", "max_uses"]
    batch = []
    for cid in range(1, n + 1):
        start = fake.date_between(start_date="-2y", end_date="today")
        end = start + timedelta(days=random.randint(10, 180))
        batch.append((
            cid,
            f"PROMO{cid:05d}",
            round(random.uniform(5.0, 50.0), 2),
            start.isoformat(),
            end.isoformat(),
            random.choice([None, 100, 500, 1000, 5000]),
        ))
    copy_batch(cur, "coupons", cols, batch)


def gen_orders(cur, n, n_users, address_map):
    print(f"-> orders: {n:,}")
    cols = ["order_id", "user_id", "address_id", "status", "total_amount", "created_at", "updated_at"]
    batch = []
    for oid in range(1, n + 1):
        uid = random.randint(1, n_users)
        addr_id = random.choice(address_map[uid]) if address_map.get(uid) else None
        created = random_datetime()
        batch.append((
            oid,
            uid,
            addr_id,
            random.choice(ORDER_STATUSES),
            0,  # total_amount recalculado depois, se quiser, via UPDATE agregando order_items
            created,
            created,
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "orders", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "orders", cols, batch)


def gen_order_items(cur, n_orders, n_variants, max_items):
    print(f"-> order_items: ate {n_orders * max_items:,}")
    cols = ["order_id", "item_seq", "variant_id", "quantity", "unit_price"]
    batch = []
    for oid in range(1, n_orders + 1):
        n_items = random.randint(1, max_items)
        for seq in range(1, n_items + 1):
            batch.append((
                oid,
                seq,
                random.randint(1, n_variants),
                random.randint(1, 5),
                round(random.uniform(10.0, 3000.0), 2),
            ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "order_items", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "order_items", cols, batch)


def gen_order_coupons(cur, n_orders, n_coupons, rate):
    n_target = int(n_orders * rate)
    print(f"-> order_coupons: ~{n_target:,}")
    cols = ["order_id", "coupon_id", "applied_discount"]
    batch = []
    order_ids = random.sample(range(1, n_orders + 1), min(n_target, n_orders))
    for oid in order_ids:
        batch.append((oid, random.randint(1, n_coupons), round(random.uniform(5.0, 200.0), 2)))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "order_coupons", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "order_coupons", cols, batch)


def gen_payments(cur, n_orders):
    print(f"-> payments: {n_orders:,}")
    cols = ["payment_id", "order_id", "method", "amount", "status", "processed_at"]
    batch = []
    for pid in range(1, n_orders + 1):
        batch.append((
            pid,
            pid,  # 1 pagamento por pedido, simplificando
            random.choice(PAYMENT_METHODS),
            round(random.uniform(10.0, 5000.0), 2),
            random.choice(PAYMENT_STATUSES),
            random_datetime(),
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "payments", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "payments", cols, batch)


def gen_shipments(cur, n_orders, rate):
    n_target = int(n_orders * rate)
    print(f"-> shipments: ~{n_target:,}")
    cols = ["order_id", "carrier", "tracking_code", "shipped_at", "delivered_at", "status"]
    batch = []
    order_ids = random.sample(range(1, n_orders + 1), n_target)
    for oid in order_ids:
        shipped = random_datetime()
        delivered = shipped + timedelta(days=random.randint(1, 20)) if random.random() < 0.8 else None
        batch.append((
            oid,
            random.choice(["Correios", "Jadlog", "Loggi", "Total Express", "FedEx"]),
            fake.bothify(text="??########BR"),
            shipped,
            delivered,
            random.choice(SHIPMENT_STATUSES),
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "shipments", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "shipments", cols, batch)


def gen_reviews(cur, n, n_products, n_users):
    print(f"-> reviews: ate {n:,} (unicidade product_id+user_id)")
    cols = ["review_id", "product_id", "user_id", "rating", "comment", "created_at"]
    batch = []
    seen = set()
    rid = 1
    attempts = 0
    max_attempts = n * 3
    while rid <= n and attempts < max_attempts:
        attempts += 1
        pid = random.randint(1, n_products)
        uid = random.randint(1, n_users)
        key = (pid, uid)
        if key in seen:
            continue
        seen.add(key)
        batch.append((
            rid,
            pid,
            uid,
            random.randint(1, 5),
            fake.sentence(nb_words=15),
            random_datetime(),
        ))
        rid += 1
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "reviews", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "reviews", cols, batch)


def gen_wishlists(cur, n, n_users):
    print(f"-> wishlists: {n:,}")
    cols = ["wishlist_id", "user_id", "name", "created_at"]
    batch = []
    for wid in range(1, n + 1):
        batch.append((
            wid,
            random.randint(1, n_users),
            random.choice(["Minha Lista", "Desejos de Natal", "Aniversario", "Casa Nova", "Favoritos"]),
            random_datetime(),
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "wishlists", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "wishlists", cols, batch)


def gen_wishlist_items(cur, n_wishlists, n_products, max_items):
    print(f"-> wishlist_items: ate {n_wishlists * max_items:,}")
    cols = ["wishlist_id", "product_id", "added_at"]
    batch = []
    for wid in range(1, n_wishlists + 1):
        n_items = random.randint(1, max_items)
        products = random.sample(range(1, n_products + 1), min(n_items, n_products))
        for pid in products:
            batch.append((wid, pid, random_datetime()))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "wishlist_items", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "wishlist_items", cols, batch)


def gen_audit_log(cur, n, n_users):
    print(f"-> audit_log: {n:,}")
    cols = ["log_id", "user_id", "entity_type", "entity_id", "action", "payload", "created_at"]
    batch = []
    for lid in range(1, n + 1):
        batch.append((
            lid,
            random.randint(1, n_users) if random.random() < 0.9 else None,
            random.choice(AUDIT_ENTITIES),
            random.randint(1, n_users),
            random.choice(AUDIT_ACTIONS),
            '{"source": "generator"}',
            random_datetime(),
        ))
        if len(batch) >= BATCH_SIZE:
            copy_batch(cur, "audit_log", cols, batch)
            batch.clear()
    if batch:
        copy_batch(cur, "audit_log", cols, batch)


TABLES_IN_DEPENDENCY_ORDER = [
    "wishlist_items", "wishlists", "reviews", "shipments", "payments",
    "order_coupons", "order_items", "orders", "coupons", "product_suppliers",
    "product_variants", "products", "suppliers", "categories", "audit_log",
    "addresses", "user_profiles", "users",
]


def truncate_all(cur):
    print("Truncando todas as tabelas (CASCADE)...")
    tables = ", ".join(TABLES_IN_DEPENDENCY_ORDER)
    cur.execute(f"TRUNCATE {tables} RESTART IDENTITY CASCADE;")


def main():
    args = parse_args()
    scale = args.scale
    t = {k: (scaled(v, scale) if isinstance(v, int) else v) for k, v in TARGET_ROWS.items()}

    print(f"Conectando a {args.dsn} (scale={scale})...")
    conn = psycopg2.connect(args.dsn)
    conn.autocommit = False
    cur = conn.cursor()

    start = time.time()
    try:
        if args.truncate:
            truncate_all(cur)
            conn.commit()

        gen_users(cur, t["users"]); conn.commit()
        gen_user_profiles(cur, t["users"]); conn.commit()
        address_map = gen_addresses(cur, t["users"], t["addresses_per_user_max"]); conn.commit()

        gen_categories(cur, t["categories"]); conn.commit()
        gen_suppliers(cur, t["suppliers"]); conn.commit()
        gen_products(cur, t["products"], t["categories"]); conn.commit()
        n_variants = gen_product_variants(cur, t["products"], t["variants_per_product_max"]); conn.commit()
        gen_product_suppliers(cur, t["products"], t["suppliers"], t["product_suppliers_per_product_max"]); conn.commit()
        gen_coupons(cur, t["coupons"]); conn.commit()

        gen_orders(cur, t["orders"], t["users"], address_map); conn.commit()
        gen_order_items(cur, t["orders"], n_variants, t["items_per_order_max"]); conn.commit()
        gen_order_coupons(cur, t["orders"], t["coupons"], t["order_coupon_rate"]); conn.commit()
        gen_payments(cur, t["orders"]); conn.commit()
        gen_shipments(cur, t["orders"], t["shipment_rate"]); conn.commit()

        gen_reviews(cur, t["reviews"], t["products"], t["users"]); conn.commit()
        gen_wishlists(cur, t["wishlists"], t["users"]); conn.commit()
        gen_wishlist_items(cur, t["wishlists"], t["products"], t["items_per_wishlist_max"]); conn.commit()

        gen_audit_log(cur, t["audit_log"], t["users"]); conn.commit()

        # Ajusta as sequences (bigserial) para o proximo valor livre, ja que
        # inserimos IDs explicitos via COPY.
        print("Ajustando sequences...")
        seq_tables = [
            ("users", "user_id"), ("addresses", "address_id"), ("suppliers", "supplier_id"),
            ("categories", "category_id"), ("products", "product_id"),
            ("product_variants", "variant_id"), ("coupons", "coupon_id"),
            ("orders", "order_id"), ("payments", "payment_id"), ("reviews", "review_id"),
            ("wishlists", "wishlist_id"), ("audit_log", "log_id"),
        ]
        for table, pk in seq_tables:
            cur.execute(
                f"SELECT setval(pg_get_serial_sequence('{table}', '{pk}'), COALESCE((SELECT MAX({pk}) FROM {table}), 1))"
            )
        conn.commit()

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    elapsed = time.time() - start
    print(f"Concluido em {elapsed:.1f}s")


if __name__ == "__main__":
    main()