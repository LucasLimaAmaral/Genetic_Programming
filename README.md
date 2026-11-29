# Otimizador de consultas por programação genética sobre álgebra relacional

Trabalho de Conclusão de Curso — Bacharelado em Ciência da Computação, Universidade Veiga de Almeida (UVA).

O sistema converte uma consulta SQL em uma expressão de álgebra relacional e procura, por
programação genética (DEAP), uma expressão equivalente de menor custo estimado. A mutação e o
cruzamento são as próprias regras de equivalência da álgebra relacional, e a aptidão vem de um
modelo de custo baseado nas estatísticas do catálogo (nº de tuplas, valores distintos).

Fluxo: **SQL → expressão algébrica (sql2ra) → otimização por PG (otimizador_ra)**.

## Estrutura

```
sistema/                 código do otimizador
  sql2ra.py              conversor SQL → álgebra relacional (árvore inicial)
  otimizador_ra.py       PG com DEAP: regras de equivalência, modelo de custo, verificação
  ra2sql.py              álgebra relacional → SQL (fora do escopo final do TCC; usado só por --sql)
  catalogo_exemplo.json  catálogo de exemplo (banco dos slides)

banco/
  populate_ecommerce_db.py     popula o banco PostgreSQL de e-commerce usado nos testes
  gerar_catalogo_postgres.sql  extrai o catálogo (JSON) das estatísticas do PostgreSQL

kit_testes_tcc_v2/       bateria de testes do TCC (versão atual) — ver LEIA-ME.md da pasta
  rodar_testes.py, consultas.py, kit/

testes/                  primeira versão dos testes (substituída pelo kit v2)
  sql2ra/                validação diferencial do sql2ra.py contra o PostgreSQL

resultados_tcc/          relatórios gerados a partir das execuções no banco de e-commerce
  RELATORIO_final.md     versão final (original × PG)
  RELATORIO.md           versão anterior
```

## Instalação

Python 3.10 ou mais novo e um PostgreSQL local.

```
pip install -r requirements.txt
```

## Uso rápido

```
cd sistema
python sql2ra.py --arvore "SELECT nome FROM aluno WHERE idade > 18"
python otimizador_ra.py --exemplos
python otimizador_ra.py --testar
python otimizador_ra.py --catalogo catalogo.json "SELECT ..."
```

Para gerar o catálogo a partir do banco (troque `loja` pelo nome do banco):

```
psql -d loja -At -f banco/gerar_catalogo_postgres.sql -o catalogo.json
```

## Testes do TCC

A partir da raiz do repositório:

```
# teste rápido (os números não servem para o TCC)
python kit_testes_tcc_v2/rodar_testes.py --sistema sistema --dbname loja --user postgres --password SUA_SENHA --rapido

# bateria completa
python kit_testes_tcc_v2/rodar_testes.py --sistema sistema --dbname loja --user postgres --password SUA_SENHA --populate "PARÂMETROS DO POPULATE"
```

Detalhes de cada etapa em `kit_testes_tcc_v2/LEIA-ME.md`.
