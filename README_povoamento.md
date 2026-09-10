# Povoamento artificial do banco (schema_atual.sql)

Script: `populate_ecommerce_db.py`

## Instalação

```bash
pip install -r requirements.txt
```

## Teste rápido (sem tocar no banco)

```bash
python populate_ecommerce_db.py --num-users 5000 --dry-run
```

Isso só gera os dados em memória e mostra a contagem de linhas por
tabela, sem abrir conexão com o Postgres — bom para validar antes de
rodar a carga completa.

## Carga completa (>1 milhão de usuários)

```bash
python populate_ecommerce_db.py \
    --host localhost --port 5432 --dbname loja \
    --user postgres --password SUASENHA \
    --num-users 1100000 \
    --truncate
```

`--truncate` limpa (TRUNCATE ... CASCADE) todas as tabelas antes de
popular. **É destrutivo** — use só se o banco já foi criado a partir de
`schema_atual.sql` e está vazio ou pode ser reiniciado.

## O que o script gera

| Camada | Tabelas | Observações |
|---|---|---|
| Catálogo (gerado 1x) | categories, suppliers, products, product_suppliers, product_variants, coupons | árvore de categorias com 3 níveis; 1–5 variações por produto |
| Por usuário (em lotes) | users, user_profiles, addresses, orders, order_items, payments, shipments, order_coupons, reviews, wishlists, wishlist_items, audit_log | ~22% dos usuários nunca compraram; reviews só em produtos efetivamente comprados; 1 endereço marcado como `is_default` por usuário |

Ao final, o script:
1. Reajusta (`setval`) todas as sequences do Postgres para o maior ID
   inserido, para que a aplicação continue inserindo normalmente depois.
2. Executa `REFRESH MATERIALIZED VIEW mv_product_sales_summary`
   (pule com `--skip-refresh-mv` se quiser fazer isso manualmente depois).

## Ajustando o volume

```bash
python populate_ecommerce_db.py \
    --num-users 1200000 \
    --num-products 30000 \
    --num-suppliers 300 \
    --num-coupons 500 \
    --chunk-size 20000 \
    --truncate
```

- `--chunk-size` controla quantos usuários (e tudo que depende deles)
  são gerados/enviados por COPY antes de cada `COMMIT`. Valores maiores
  = menos overhead de transação, porém mais RAM usada por lote.
- Com 1.1M usuários o volume final fica em torno de **10–15 milhões de
  linhas** somando todas as tabelas (pedidos, itens, pagamentos,
  reviews, wishlists, etc.) — o tempo de execução depende do hardware
  e da conexão com o banco; rode primeiro com `--dry-run` e/ou um
  `--num-users` menor para estimar a velocidade antes da carga cheia.

## Por que COPY em vez de INSERT

Para >1 milhão de usuários (e dezenas de milhões de linhas nas tabelas
dependentes), `INSERT` linha a linha seria proibitivamente lento. O
script usa `COPY ... FROM STDIN` (via `psycopg2.copy_expert`), que é a
via mais rápida de carga em massa no PostgreSQL, processando os dados
em lotes para manter o uso de memória constante independentemente do
volume total.
