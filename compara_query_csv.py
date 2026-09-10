"""
Script para consultar o PostgreSQL e comparar o resultado com um arquivo CSV existente,
verificando se os dados batem.

Requisitos:
    pip install psycopg2-binary pandas

Uso:
    python compara_query_csv.py
"""

import pandas as pd
import psycopg2

# ----------------------------
# Configurações de conexão
# ----------------------------
DB_CONFIG = {
    "host": "localhost",
    "port": 5432,
    "dbname": "Ecomerce",
    "user": "postgres",
    "password": "admin",
}

# Query que será executada (deve trazer os mesmos dados que estão no CSV)
QUERY = """
    SELECT orders.order_id, orders.status, orders.total_amount, orders.created_at FROM orders
"""

# Caminho do CSV já existente que será usado na comparação
CAMINHO_CSV = "D:/Genetic_Programming/saidas/query_result.csv"

def consultar_banco(db_config: dict, query: str) -> pd.DataFrame:
    """Executa a query no PostgreSQL e retorna um DataFrame."""
    conn = psycopg2.connect(**db_config)
    try:
        df = pd.read_sql_query(query, conn)
    finally:
        conn.close()
    return df
 
 
def comparar_datasets(df_banco: pd.DataFrame, df_csv: pd.DataFrame) -> None:
    """
    Compara o dataset do banco com o do CSV como um todo (sem precisar de coluna chave):
    - Verifica se as colunas são as mesmas
    - Verifica se a quantidade de linhas é a mesma
    - Verifica se, ignorando a ordem das linhas, os dois conjuntos de dados são idênticos
    """
    df_banco = df_banco.copy()
    df_csv = df_csv.copy()
 
    # 1) Compara os nomes das colunas (independente da ordem)
    colunas_banco = set(df_banco.columns)
    colunas_csv = set(df_csv.columns)
 
    if colunas_banco != colunas_csv:
        so_banco = colunas_banco - colunas_csv
        so_csv = colunas_csv - colunas_banco
        print("⚠️ As colunas são diferentes entre banco e CSV!")
        if so_banco:
            print(f"   Colunas só no banco: {so_banco}")
        if so_csv:
            print(f"   Colunas só no CSV:   {so_csv}")
        print("\nComparação abortada — ajuste a QUERY para trazer as mesmas colunas do CSV.")
        return
 
    # Usa a ordem de colunas do CSV como referência para ambos
    colunas = list(df_csv.columns)
    df_banco = df_banco[colunas]
    df_csv = df_csv[colunas]
 
    # 2) Compara a quantidade de linhas
    print(f"Linhas no banco: {len(df_banco)}")
    print(f"Linhas no CSV:   {len(df_csv)}")
 
    # 3) Normaliza tudo para string (evita falso positivo por tipo: int vs float, etc.)
    #    e ordena as linhas pelo conteúdo completo, já que não há coluna chave.
    #    Assim, a ordem original das linhas não importa para a comparação.
    df_banco_str = df_banco.astype(str).sort_values(by=colunas).reset_index(drop=True)
    df_csv_str = df_csv.astype(str).sort_values(by=colunas).reset_index(drop=True)
 
    if df_banco_str.equals(df_csv_str):
        print("\n✅ Os dados batem! O CSV é idêntico ao resultado da query.")
        return
 
    # Se não bateu, tenta ajudar a apontar onde está a diferença
    if len(df_banco_str) != len(df_csv_str):
        print("\n⚠️ Quantidade de linhas diferente — isso já indica que os dados não batem.")
 
        # Mostra linhas que existem em um lado e não no outro (usando a linha inteira como chave)
        linhas_banco = set(map(tuple, df_banco_str.values))
        linhas_csv = set(map(tuple, df_csv_str.values))
 
        so_no_banco = linhas_banco - linhas_csv
        so_no_csv = linhas_csv - linhas_banco
 
        if so_no_banco:
            print(f"\nLinhas presentes apenas no BANCO ({len(so_no_banco)}):")
            for linha in list(so_no_banco)[:10]:  # mostra até 10 para não poluir o terminal
                print(dict(zip(colunas, linha)))
 
        if so_no_csv:
            print(f"\nLinhas presentes apenas no CSV ({len(so_no_csv)}):")
            for linha in list(so_no_csv)[:10]:
                print(dict(zip(colunas, linha)))
    else:
        print("\n⚠️ Mesma quantidade de linhas, mas o conteúdo é diferente.")
        diferencas = df_banco_str.compare(df_csv_str)
        print(f"\nForam encontradas diferenças em {len(diferencas)} linha(s) (após ordenar ambos os lados):")
        print(diferencas)
 
        diferencas.to_csv("diferencas_encontradas.csv")
        print("\nDiferenças salvas em 'diferencas_encontradas.csv'")
 
 
if __name__ == "__main__":
    print("Consultando banco de dados...")
    df_banco = consultar_banco(DB_CONFIG, QUERY)
 
    print("Lendo arquivo CSV...")
    df_csv = pd.read_csv(CAMINHO_CSV)
 
    print("Comparando os datasets...\n")
    comparar_datasets(df_banco, df_csv)