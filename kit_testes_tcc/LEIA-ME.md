# Kit de testes do TCC — otimizador de álgebra relacional por programação genética

Este kit roda no **seu** computador a bateria de testes dos objetivos específicos do TCC,
sobre o banco de e-commerce gerado pelo `populate_ecommerce_db.py`. Ao final, junta tudo
em `resultados_tcc.zip`.

**Escopo:** SQL → expressão de álgebra relacional → otimização por programação genética
(PG). Nada é convertido de volta para SQL, e nenhuma expressão otimizada é executada no
PostgreSQL. O banco serve só para três coisas: tirar as estatísticas do catálogo, contar
linhas reais para conferir as estimativas e registrar a versão.

---

## 1. Pré-requisitos

- O banco já populado (por exemplo, `loja`).
- Python 3.9 ou mais novo, com:
  ```
  pip install deap psycopg2-binary
  pip install matplotlib        # opcional: gera as figuras
  ```
  Sem o `psycopg2`, o kit usa o programa `psql`, se ele estiver no PATH.
- **Copie o seu `sql2ra.py` e o seu `otimizador_ra.py` para a pasta `sistema/`.** Se
  preferir, indique outra pasta com `--sistema CAMINHO`. O kit registra o SHA-256 dos dois
  arquivos, para o TCC poder dizer exatamente qual versão produziu os números.

Ao iniciar, o kit confere se o seu código tem todas as funções que ele usa. Se você
renomeou alguma função na versão nova, ele avisa logo no início qual falta.

## 2. Teste rápido (uns 5 a 10 minutos)

```
python rodar_testes.py --dbname loja --user postgres --password SUA_SENHA --rapido
```

Se terminar com `pacote gravado em ...resultados_tcc_rapido.zip`, está tudo funcionando.
**Os números do modo rápido não servem para o TCC**, porque a PG roda com 20 indivíduos e
10 gerações.

## 3. Bateria completa (estimativa: 45 min a 2h)

1. Preencha o `ficha_ambiente.txt`.
2. Feche programas pesados e deixe o notebook na tomada.
3. Rode:
   ```
   python rodar_testes.py --dbname loja --user postgres --password SUA_SENHA --populate "PARÂMETROS DO POPULATE"
   ```
4. Envie o **`resultados_tcc.zip`**.

Se a bateria parar no meio, rode o mesmo comando de novo: o que já terminou é pulado.
Para refazer só algumas etapas, use `--etapas comparacao,relatorio --refazer`.

---

## 4. O que cada etapa mede, por objetivo

| Objetivo específico | Etapa | O que é medido |
|---|---|---|
| — | `ambiente` | Hardware, versões (Python, DEAP, PostgreSQL), SHA-256 do sistema |
| 3 | `catalogo` | n_r e V(A,r) de cada tabela/coluna (`pg_class`, `pg_stats`), comparados com `count(*)` |
| **1** Conversor SQL → AR | `conversor` | Conversão de 49 consultas; referências válidas no catálogo; tempo de conversão; estrutura da árvore (nós, ×, ⋈, σ); **as traduções JOIN e vírgulas executadas nos mesmos bancos dão o mesmo resultado** |
| **2** PG com regras como operadores | `regras` | Lista das regras e da aptidão no DEAP; quantas reescritas cada regra oferece na expressão inicial; **teste de cada regra e de cada cruzamento por execução** (nº de reescritas verificadas, falhas) |
| **3** Aptidão = modelo de custo | `custo` | Exemplo nó a nó com as fórmulas; **estimativas × contagens reais** (filtros, junções de duas tabelas, resultado), com q-erro |
| **5** Original × PG × heurística | `comparacao` | Custo da expressão original, da PG (10 sementes), da heurística clássica, da programação dinâmica, da subida de encosta e da busca aleatória; melhor conhecido; **testes de Wilcoxon** |
| **4** Verificação por execução | `verificacao` | Resumo das verificações da PG; reverificação independente em 200 novos bancos; **teste de mutação**: quantas expressões erradas de propósito a verificação detecta |
| **6** Parâmetros | `parametros` | População, gerações, cruzamento/mutação: custo final, taxa de sucesso, geração do melhor, avaliações até o melhor, tempo |
| — | `relatorio` | `RELATORIO.md` com as tabelas por objetivo, CSVs e figuras |
| — | `pacote` | `resultados_tcc.zip` |

### Os métodos de comparação (etapa `comparacao`)

Todos partem da mesma expressão original e usam o mesmo modelo de custo.

- **Heurística clássica:** é a otimização dos livros-texto (objetivo 5). Desmembra σ,
  desce cada σ até a sua tabela, troca σ(×) por ⋈, junta primeiro as relações mais
  restritivas e desce π.
- **Programação dinâmica + subida de encosta:** é o algoritmo de otimizadores reais
  (System R, com árvores *bushy*). Dá a referência de "ótimo". Uma enumeração exaustiva
  das regras não é viável, porque com 3 tabelas já passa de 30 mil expressões distintas.
- **Subida de encosta e busca aleatória:** usam as mesmas regras e o mesmo número de
  avaliações da PG. Separam o mérito da busca evolutiva do mérito das próprias regras.
- **Melhor conhecido:** o menor custo achado por qualquer método, nas duas formas da
  consulta. As duas formas pedem o mesmo resultado, então o melhor plano de uma vale para
  a outra.

### Por que o teste de mutação (etapa `verificacao`)

Uma verificação que nunca acusa nada só prova algo se ela for **capaz** de acusar. O kit
cria expressões erradas de propósito:
- tira um filtro;
- inverte uma comparação;
- troca > por ≥;
- muda uma constante;
- tira uma condição de junção.

Depois mede quantas a verificação detecta. Ele faz isso com dois geradores de bancos:
- o gerador **dirigido** pela consulta, que é o usado pelo otimizador;
- um gerador **ingênuo**, com valores independentes.

A comparação entre os dois justifica o gerador dirigido.

---

## 5. Como ler o log

O log completo fica em `resultados/log.txt`. A tela mostra o mesmo conteúdo, sem os
detalhes miúdos. Use `--detalhado` para ver também curvas por geração, expressões
completas e fórmulas. Cada etapa abre com um cabeçalho assim:

```
ETAPA: comparacao
Objetivo do TCC atendido: (5) comparar o custo estimado da expressão gerada ...
Como esta etapa mede:
   • PG: 10 execuções independentes (sementes 1–10), população 60, 40 gerações; ...
```

Símbolos usados nas linhas do log:
- `→` é uma ação sendo executada.
- `•` é um número obtido.
- `✓` indica uma conferência que passou.
- `⚠` é um aviso.
- `✗` é um erro.

Exemplo de linha de uma execução da PG:

```
• semente  3: custo 1,70 × 10^13 → 2.292 (÷7,41 × 10^9); melhor na geração 6 de 40
  (780 de 4.860 avaliações); 2,1 s; verificação: 80 bancos, 61 com resultado, 0 divergências
```

Ela diz:
- o custo estimado antes e depois da otimização;
- quantas vezes a expressão ficou mais barata;
- em que geração e com quantas avaliações o melhor apareceu;
- o tempo da execução;
- em quantos bancos aleatórios o resultado foi conferido, e em quantos deles a consulta
  devolveu alguma linha.

Nos bancos vazios a comparação testa pouco. Por isso essa contagem aparece no log.

---

## 6. Arquivos gerados (pasta `resultados/`)

| Arquivo | Conteúdo |
|---|---|
| `log.txt` | Diário completo da bateria |
| `RELATORIO.md` | Tabelas prontas, organizadas por objetivo |
| `tab_*.csv` | As mesmas tabelas em CSV (separador `;`), para gráficos |
| `fig_*.png` | Figuras de convergência (se houver matplotlib) |
| `<etapa>.json` | Dados brutos de cada etapa (todas as execuções, expressões, curvas) |

## 7. Limitações a declarar no TCC

- O ganho é medido em **custo estimado**, não em tempo de execução. É o mesmo critério que
  otimizadores reais usam para comparar planos sem executá-los. A etapa `custo` mostra
  quanto as estimativas de cardinalidade erram.
- A verificação por execução usa bancos pequenos aleatórios. O teste de mutação mede a
  capacidade de detecção dela.
- "Melhor conhecido" não é prova de ótimo.

## 8. Problemas comuns

- `ModuleNotFoundError: deap`: rode `pip install deap`.
- `Não encontrei sql2ra.py ...`: copie os arquivos do sistema para `sistema/`.
- `... não existe (o kit usa para: ...)`: a versão nova do otimizador mudou o nome de uma
  função. Ajuste o nome em `kit/sistema.py` ou no seu código.
- `password authentication failed`: confira `--user` e `--password`.
- Sem PostgreSQL à mão:
  ```
  python rodar_testes.py --sem-banco --catalogo catalogo.json --rapido
  ```
  Nesse modo, as contagens reais da etapa `custo` ficam de fora.
- Se uma etapa der erro, a bateria segue para a próxima. O erro completo fica no
  `log.txt`, que vai junto no zip.
