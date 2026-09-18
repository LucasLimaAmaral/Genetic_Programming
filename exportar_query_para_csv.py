"""
Script para consultar um banco PostgreSQL e salvar o resultado em um arquivo CSV.

Requisitos:
    pip install psycopg2-binary

Uso:
    python exporta_query_csv.py
"""

import csv
import psycopg2

# ----------------------------
# Configurações de conexão
# ----------------------------
DB_CONFIG = {
    "host": "localhost",       # endereço do servidor PostgreSQL
    "port": 5432,               # porta padrão do PostgreSQL
    "dbname": "Ecomerce",      # nome do banco de dados
    "user": "postgres",      # usuário
    "password": "admin",  # senha
}

# Query que será executada
QUERY = """
    SELECT 
    orders.order_id AS id_pedido,
    users.full_name AS nome_user,
    users.email AS email_user,
    user_profiles.loyalty_points AS pontos_fidelidade,
    addresses.city AS cidade,
    addresses.state AS estado,
    orders.total_amount AS valor_pedido,
    orders.status AS status_pedido,
    payments.method AS metodo_pagamento,
    payments.status AS status_pagamento,
    shipments.carrier AS transportadora,
    shipments.status AS status_entrega
    FROM orders
    INNER JOIN users 
        ON orders.user_id = users.user_id
    LEFT JOIN user_profiles 
        ON users.user_id = user_profiles.user_id
    LEFT JOIN addresses 
        ON orders.address_id = addresses.address_id
    LEFT JOIN payments 
        ON orders.order_id = payments.order_id
    LEFT JOIN shipments 
    ON orders.order_id = shipments.order_id
    ORDER BY orders.created_at DESC;
    
    
"""

# Nome do arquivo CSV de saída
ARQUIVO_SAIDA = "D:/Genetic_Programming/saidas/query_result.csv"


def exportar_query_para_csv(db_config: dict, query: str, arquivo_saida: str) -> None:
    """Conecta ao PostgreSQL, executa a query e salva o resultado em um CSV."""
    conn = None
    try:
        # Conecta ao banco
        conn = psycopg2.connect(**db_config)
        cursor = conn.cursor()

        # Executa a query
        cursor.execute(query)

        # Pega os nomes das colunas (cabeçalho do CSV)
        colunas = [desc[0] for desc in cursor.description]

        # Busca todos os resultados
        linhas = cursor.fetchall()

        # Escreve no arquivo CSV
        with open(arquivo_saida, mode="w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(colunas)   # cabeçalho
            writer.writerows(linhas)   # dados

        print(f"Exportação concluída! {len(linhas)} linhas salvas em '{arquivo_saida}'.")

    except psycopg2.Error as e:
        print(f"Erro ao conectar ou executar a query no PostgreSQL: {e}")

    finally:
        if conn is not None:
            cursor.close()
            conn.close()


if __name__ == "__main__":
    exportar_query_para_csv(DB_CONFIG, QUERY, ARQUIVO_SAIDA)