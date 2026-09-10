"""
diagnostico_conexao.py

Roda a mesma chamada de conexão do populate_ecommerce_db.py, mas captura
o UnicodeDecodeError e mostra exatamente qual trecho de texto (e de onde
ele provavelmente vem) está quebrando a decodificação UTF-8. Também lista
todas as variáveis de ambiente que contêm caracteres não-ASCII, que são
as suspeitas mais prováveis.

Uso:
    python diagnostico_conexao.py --host localhost --port 5432 --dbname loja --user postgres --password admin
"""
import argparse
import os
import sys

import psycopg2

p = argparse.ArgumentParser()
p.add_argument("--host", default="localhost")
p.add_argument("--port", default=5432, type=int)
p.add_argument("--dbname", default="postgres")
p.add_argument("--user", default="postgres")
p.add_argument("--password", default="")
args = p.parse_args()

print("=" * 70)
print("1) Variaveis de ambiente com caracteres nao-ASCII (suspeitas):")
print("=" * 70)
found_any = False
for key, value in sorted(os.environ.items()):
    try:
        value.encode("ascii")
    except UnicodeEncodeError:
        found_any = True
        print(f"  {key} = {value!r}")
if not found_any:
    print("  (nenhuma encontrada -- estranho, o problema deve estar em outro lugar)")

print()
print("=" * 70)
print("2) Tentando conectar (para capturar o erro exato)...")
print("=" * 70)
try:
    conn = psycopg2.connect(
        host=args.host, port=args.port, dbname=args.dbname,
        user=args.user, password=args.password, gssencmode="disable",
    )
    print("Conectou sem erro! (o problema pode ter sido resolvido)")
    conn.close()
except UnicodeDecodeError as e:
    data = e.object
    start = max(0, e.start - 80)
    end = min(len(data), e.end + 80)
    chunk = data[start:end]
    print(f"\nUnicodeDecodeError capturado. Tamanho total do buffer: {len(data)} bytes")
    print(f"Byte problematico na posicao {e.start} (contexto {start}-{end}):\n")
    print("  bytes brutos:", chunk)
    for enc in ("cp1252", "latin-1", "cp850", "cp437"):
        try:
            print(f"  decodificado como {enc}: {chunk.decode(enc, errors='replace')!r}")
        except Exception as ex:
            print(f"  falhou como {enc}: {ex}")
except Exception as e:
    print(f"\nOutro tipo de erro (isso e' bom sinal, o bug do encoding sumiu): "
          f"{type(e).__name__}: {e}")

print("\nFIM DO DIAGNOSTICO")
