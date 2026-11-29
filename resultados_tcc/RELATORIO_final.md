# Resultados da bateria de testes do otimizador

Dados da bateria completa de 2026-11-22T18:45:53, kit 2.0 (21/11/2026).

Ambiente: AMD Ryzen 7 5700X 8-Core Processor, 31.9 GB; Windows-11-10.0.26200-SP0; Python 3.14.10; DEAP 1.4; PostgreSQL 18.6 on x86_64-windows.
- `sql2ra.py` SHA-256 `7ce89ce92d0d3e223ea8fa9784a5340571e50397f379ac72bb948556df85a939`
- `otimizador_ra.py` SHA-256 `2afdfdd57a53d378dc74016dccd4e8c9c48e9c42a03c20f1e368e0e8be28e53a`

## Objetivo 1 — Conversor SQL → álgebra relacional

49 de 49 consultas convertidas; 49 com todas as referências de atributo válidas no catálogo. Tempo mediano de conversão: 0,15 ms.

| consulta | forma | nós | × | ⋈ | σ | tempo (ms) |
|---|---|---|---|---|---|---|
| Q1 | join | 7 | 0 | 2 | 1 | 0,10 |
| Q1 | virgulas | 7 | 2 | 0 | 1 | 0,10 |
| Q2 | join | 9 | 0 | 3 | 1 | 0,14 |
| Q2 | virgulas | 9 | 3 | 0 | 1 | 0,13 |
| Q3 | join | 11 | 0 | 4 | 1 | 0,16 |
| Q3 | virgulas | 11 | 4 | 0 | 1 | 0,15 |
| Q4 | join | 10 | 0 | 3 | 1 | 0,17 |
| Q4 | virgulas | 10 | 3 | 0 | 1 | 0,16 |
| Q5 | join | 11 | 0 | 4 | 1 | 0,17 |
| Q5 | virgulas | 11 | 4 | 0 | 1 | 0,16 |
| Q6 | join | 9 | 0 | 3 | 1 | 0,15 |
| Q6 | virgulas | 9 | 3 | 0 | 1 | 0,14 |
| Q7 | join | 13 | 0 | 5 | 1 | 0,19 |
| Q7 | virgulas | 13 | 5 | 0 | 1 | 0,17 |
| Q8 | join | 11 | 0 | 4 | 1 | 0,15 |
| Q8 | virgulas | 11 | 4 | 0 | 1 | 0,14 |

Equivalência das traduções JOIN × vírgulas, por execução: 13 de 13 consultas deram o mesmo resultado em todos os bancos.

| consulta | equivalentes | bancos | com resultado |
|---|---|---|---|
| Q1 | sim | 80 | 64 |
| Q2 | sim | 80 | 60 |
| Q3 | sim | 80 | 60 |
| Q4 | sim | 80 | 62 |
| Q5 | sim | 80 | 60 |
| Q6 | sim | 80 | 60 |
| Q7 | sim | 80 | 60 |
| Q8 | sim | 80 | 60 |
| C2 | sim | 80 | 64 |
| C3 | sim | 80 | 60 |
| C4 | sim | 80 | 60 |
| C5 | sim | 80 | 60 |
| C6 | sim | 80 | 60 |

## Objetivo 2 — Regras de equivalência como operadores genéticos

9 funções de regras; aptidão com pesos [-1.0, -1.0] (custo estimado, nº de nós). Teste por execução: **nenhuma falha** em 8.305 reescritas verificadas.
Bancos usados: 103.680, dos quais 77% com resultado não vazio.

| regra | reescritas verificadas |
|---|---|
| π: eliminar projeção intermediária (inverso do push-down) | 1.514 |
| E1 ⋈θ E2 = σθ(E1 × E2) (inverso) | 1.165 |
| comutatividade de ⋈ | 775 |
| π: push-down através da seleção | 716 |
| comutatividade de × | 527 |
| σ: push-down através da projeção | 468 |
| associatividade da junção θ | 400 |
| π: push-down através da junção | 387 |
| cruzamento | 335 |
| σ: desmembrar seleção conjuntiva | 301 |
| σθ1(E1 ⋈θ2 E2) = E1 ⋈θ1∧θ2 E2 | 268 |
| π: cascata de projeções (só a última é necessária) | 257 |
| σθ(E1 × E2) = E1 ⋈θ E2 | 193 |
| σ: juntar seleções em cascata | 191 |
| σ: comutatividade da seleção | 175 |
| σ: subir seleção acima da junção (inverso) | 169 |
| σ: push-down através da junção (lado esquerdo) | 116 |
| σ: push-down através da junção (lado direito) | 112 |
| E1 ⟕ E2 = E2 ⟖ E1 | 92 |
| comutatividade de ∩ | 52 |
| comutatividade de ∪ | 50 |
| π: projetar só o necessário antes de γ | 29 |
| σ: push-down para dentro da subconsulta (através de ρ) | 8 |
| σ: condição do HAVING sobre atributos de agrupamento desce antes de γ | 2 |
| σ distribui sobre ∪ | 1 |
| σ distribui sobre ∩ | 1 |
| σ distribui sobre − | 1 |

## Objetivo 3 — Modelo de custo com estatísticas do catálogo

O custo estimado (em acessos a bloco) calculado por este modelo é a aptidão da PG e a medida usada em todas as comparações deste relatório.

**Q1, forma join** — custo total 460.225 acessos a bloco

| operador | tuplas | blocos | custo do nó | fórmula |
|---|---|---|---|---|
| π u.full_name, o.order_id, o.total_amount | 14.439 | 63,5 | 0 | em pipeline: não muda nº de tuplas nem custo |
| &nbsp;&nbsp;σ a.state = 'RR' ∧ o.status = 'cancelled' | 14.439 | 550 | 0 | n = n_filho × sel(θ) = 2.339.176 × 0,006173 = 14.439; em pipeline (custo 0) |
| &nbsp;&nbsp;&nbsp;&nbsp;⋈ o.address_id = a.address_id | 2.339.176 | 89.090 | 262.760 | n = 2.339.176 × 2.199.268 × sel = 2.339.176 (sel = 0,00000045); hash join 2(b_l+b_r) = 173.671 + materializar 89.090 blocos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;⋈ u.user_id = o.user_id | 2.339.176 | 51.398 | 125.151 | n = 1.100.000 × 2.339.176 × sel = 2.339.176 (sel = 0,00000091); hash join 2(b_l+b_r) = 73.753 + materializar 51.398 blocos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;users AS u | 1.100.000 | 12.891 | 12.891 | n_r = 1.100.000 (catálogo); b_r = n·8 atrib·12 B / 8192 B = 12.891 blocos lidos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;orders AS o | 2.339.176 | 23.986 | 23.986 | n_r = 2.339.176 (catálogo); b_r = n·7 atrib·12 B / 8192 B = 23.986 blocos lidos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;addresses AS a | 2.199.268 | 35.437 | 35.437 | n_r = 2.199.268 (catálogo); b_r = n·11 atrib·12 B / 8192 B = 35.437 blocos lidos |

**Q1, forma virgulas** — custo total 2,18 × 10^17 acessos a bloco

| operador | tuplas | blocos | custo do nó | fórmula |
|---|---|---|---|---|
| π u.full_name, o.order_id, o.total_amount | 14.439 | 63,5 | 0 | em pipeline: não muda nº de tuplas nem custo |
| &nbsp;&nbsp;σ u.user_id = o.user_id ∧ o.address_id = a.address_id ∧ a.state = 'RR' ∧ o.status = 'cancelled' | 14.439 | 550 | 0 | n = n_filho × sel(θ) = 5,66 × 10^18 × 0,000000 = 14.439; em pipeline (custo 0) |
| &nbsp;&nbsp;&nbsp;&nbsp;× | 5,66 × 10^18 | 2,16 × 10^17 | 2,18 × 10^17 | n = 2,57 × 10^12 × 2.199.268 × sel = 5,66 × 10^18 (sel = 1,00000000); laço aninhado por blocos b_l·b_r+b_l = 2,00 × 10^15 + materializar 2,16 × 10^17 blocos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;× | 2,57 × 10^12 | 5,65 × 10^10 | 5,68 × 10^10 | n = 1.100.000 × 2.339.176 × sel = 2,57 × 10^12 (sel = 1,00000000); laço aninhado por blocos b_l·b_r+b_l = 309.203.444 + materializar 5,65 × 10^10 blocos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;users AS u | 1.100.000 | 12.891 | 12.891 | n_r = 1.100.000 (catálogo); b_r = n·8 atrib·12 B / 8192 B = 12.891 blocos lidos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;orders AS o | 2.339.176 | 23.986 | 23.986 | n_r = 2.339.176 (catálogo); b_r = n·7 atrib·12 B / 8192 B = 23.986 blocos lidos |
| &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;addresses AS a | 2.199.268 | 35.437 | 35.437 | n_r = 2.199.268 (catálogo); b_r = n·11 atrib·12 B / 8192 B = 35.437 blocos lidos |

Estimativas × contagens reais (q-erro = max(est/real, real/est); 1 = exata):

| o que foi estimado | casos | q-erro mediano | 3º quartil | máximo |
|---|---|---|---|---|
| filtros sobre uma tabela | 24 | 1,74 | 3,13 | 16,28 |
| junções de duas tabelas | 28 | 1,00 | 1,00 | 1,02 |
| resultado da consulta | 8 | 7,48 | 21,09 | 236,21 |

## Objetivo 4 — Verificação por execução em bancos aleatórios

Dentro da PG: 160 de 160 execuções confirmadas (80 bancos cada; mediana de 76% dos bancos com resultado não vazio).
Reverificação independente: 16 de 16 expressões da PG (a melhor de cada consulta em cada forma) confirmadas em 200 novos bancos cada.

Teste de mutação (expressões erradas de propósito):

| tipo de erro | mutantes | detectados (gerador dirigido) | detectados (gerador ingênuo) |
|---|---|---|---|
| fronteira | 12 | 12 (100%) | 0 (0%) |
| inverte_filtro | 52 | 52 (100%) | 7 (13%) |
| remove_filtro | 52 | 52 (100%) | 4 (8%) |
| remove_juncao | 56 | 56 (100%) | 5 (9%) |
| troca_constante | 52 | 52 (100%) | 2 (4%) |

## Objetivo 5 — Expressão original × expressão da PG (JOIN e vírgulas)

PG: 10 execuções independentes por consulta e forma (sementes 1–10), população 60, 40 gerações.

| consulta | forma | original | PG mediana [mín–máx] | original ÷ PG |
|---|---|---|---|---|
| Q1 | join | 460.225 | 85.475 [85.475–85.475] | ÷5,4 |
| Q1 | virgulas | 2,18 × 10^17 | 85.475 [85.475–85.475] | ÷2,54 × 10^12 |
| Q2 | join | 637.260 | 88.526 [88.526–104.507] | ÷7,2 |
| Q2 | virgulas | 2,50 × 10^23 | 88.526 [88.526–95.439] | ÷2,83 × 10^18 |
| Q3 | join | 2.388.202 | 160.596 [160.587–161.189] | ÷14,9 |
| Q3 | virgulas | 6,25 × 10^22 | 160.587 [160.587–161.721] | ÷3,89 × 10^17 |
| Q4 | join | 819.588 | 141.446 [140.368–161.086] | ÷5,8 |
| Q4 | virgulas | 6,26 × 10^23 | 141.446 [140.368–142.271] | ÷4,43 × 10^18 |
| Q5 | join | 33.202 | 2.033 [1.953–2.205] | ÷16,3 |
| Q5 | virgulas | 4,58 × 10^16 | 1.953 [1.953–2.205] | ÷2,35 × 10^13 |
| Q6 | join | 753.661 | 78.804 [78.804–80.838] | ÷9,6 |
| Q6 | virgulas | 6,41 × 10^21 | 78.804 [78.804–78.982] | ÷8,14 × 10^16 |
| Q7 | join | 298.753 | 96.209 [94.643–96.209] | ÷3,1 |
| Q7 | virgulas | 3,60 × 10^30 | 95.139 [94.576–101.336] | ÷3,78 × 10^25 |
| Q8 | join | 719.209 | 49.275 [49.275–54.130] | ÷14,6 |
| Q8 | virgulas | 7,80 × 10^22 | 49.293 [49.275–72.742] | ÷1,58 × 10^18 |

Testes de Wilcoxon pareados (bilaterais, exatos, sobre log do custo):

| comparação | pares | 1º melhor | empates | 2º melhor | p | conclusão |
|---|---|---|---|---|---|---|
| PG × original | 16 | 16 | 0 | 0 | 3,1 × 10^-5 | diferença significativa a 5%: PG tem custos menores |
| PG a partir de JOIN × PG a partir de vírgulas | 8 | 1 | 4 | 3 | 0,3750 | sem diferença significativa a 5% |
| original JOIN × original vírgulas | 8 | 8 | 0 | 0 | 0,0078 | diferença significativa a 5%: original JOIN tem custos menores |

Média geométrica da razão original/PG: 1,92 × 10^9×.

Em resumo: a PG reduziu o custo estimado em todas as 16 combinações de consulta e forma. Partindo da forma com vírgulas ou da forma com JOIN, ela chega a custos equivalentes, embora as expressões originais das duas formas tenham custos muito diferentes.

Consulta com maior ganho: **Q7 (virgulas)**. Original × melhor da PG:

| medida | original | PG |
|---|---|---|
| custo | 3,60 × 10^30 | 94.576 |
| produtos cartesianos | 5 | 0 |
| junções | 0 | 5 |
| maior resultado intermediário (tuplas) | 6,78 × 10^31 | 2.339.176 |
| soma das tuplas intermediárias | 6,78 × 10^31 | 5.401.956 |
| condições direto nas tabelas | 0/8 | 3/8 |

```
π[u.email, o.order_id, cp.code, sh.carrier]
└── ⋈[sh.order_id = o.order_id]
    ├── π[order_id, carrier]
    │   └── σ[status = 'returned']
    │       └── ρ[sh]
    │           └── shipments
    └── π[o.order_id, code, email]
        └── ⋈[p.order_id = o.order_id]
            ├── π[o.order_id, code, email]
            │   └── ⋈[o.user_id = u.user_id]
            │       ├── π[user_id, email]
            │       │   └── ρ[u]
            │       │       └── users
            │       └── π[o.order_id, user_id, code]
            │           └── ⋈[oc.order_id = o.order_id]
            │               ├── π[order_id, user_id]
            │               │   └── ρ[o]
            │               │       └── orders
            │               └── π[order_id, code]
            │                   └── ⋈[oc.coupon_id = cp.coupon_id]
            │                       ├── π[coupon_id, code]
            │                       │   └── σ[discount_pct > 50]
            │                       │       └── ρ[cp]
            │                       │           └── coupons
            │                       └── π[order_id, coupon_id]
            │                           └── ρ[oc]
            │                               └── order_coupons
            └── π[order_id]
                └── σ[method = 'boleto']
                    └── ρ[p]
                        └── payments
```

## Objetivo 6 — Influência dos parâmetros

Um parâmetro varia por vez; os demais ficam no padrão (população 60, 120 filhos por geração, 40 gerações, cruzamento 0,3, mutação 0,7). Cada configuração roda com 8 sementes.

**Q3 virgulas** — custo original 6,25 × 10^22

| população | custo mediano | geração do melhor | avaliações até o melhor | tempo (s) |
|---|---|---|---|---|
| 10 | 184.620 | 29,0 | 590 | 1,1 |
| 20 | 161.154 | 32,0 | 1.300 | 1,9 |
| 40 | 160.902 | 30,0 | 2.440 | 3,6 |
| 60 | 160.587 | 32,0 | 3.900 | 5,1 |
| 100 | 160.587 | 22,0 | 4.500 | 8,7 |
| 150 | 160.587 | 23,5 | 7.200 | 13,0 |

| gerações | custo mediano | geração do melhor | avaliações até o melhor | tempo (s) |
|---|---|---|---|---|
| 5 | 237.726 | 5,0 | 660 | 0,7 |
| 10 | 186.790 | 10,0 | 1.260 | 1,3 |
| 20 | 161.008 | 19,0 | 2.340 | 2,5 |
| 40 | 160.587 | 32,0 | 3.900 | 4,8 |
| 60 | 160.587 | 32,5 | 3.960 | 7,2 |
| 80 | 160.587 | 32,5 | 3.960 | 9,6 |
| 100 | 160.587 | 35,0 | 4.260 | 12,0 |

| cruz./mut. | custo mediano | geração do melhor | avaliações até o melhor | tempo (s) |
|---|---|---|---|---|
| 0,0/1,0 | 160.587 | 23,0 | 2.820 | 5,4 |
| 0,1/0,9 | 160.762 | 23,0 | 2.820 | 5,5 |
| 0,3/0,7 | 160.587 | 32,0 | 3.900 | 5,3 |
| 0,5/0,5 | 167.751 | 26,0 | 3.180 | 5,1 |
| 0,7/0,3 | 160.629 | 37,0 | 4.500 | 5,2 |
| 0,9/0,1 | 161.455 | 28,5 | 3.480 | 5,0 |

**C6 virgulas** — custo original 9,01 × 10^28

| população | custo mediano | geração do melhor | avaliações até o melhor | tempo (s) |
|---|---|---|---|---|
| 10 | 125.741 | 39,0 | 790 | 1,5 |
| 20 | 114.132 | 38,5 | 1.560 | 2,6 |
| 40 | 105.881 | 32,5 | 2.640 | 4,5 |
| 60 | 105.113 | 39,0 | 4.740 | 6,9 |
| 100 | 104.588 | 30,0 | 6.100 | 11,2 |
| 150 | 104.771 | 34,0 | 10.350 | 17,2 |

| gerações | custo mediano | geração do melhor | avaliações até o melhor | tempo (s) |
|---|---|---|---|---|
| 5 | 1,26 × 10^9 | 5,0 | 660 | 0,9 |
| 10 | 256.550 | 10,0 | 1.260 | 1,6 |
| 20 | 115.460 | 20,0 | 2.460 | 3,2 |
| 40 | 105.113 | 39,0 | 4.740 | 6,4 |
| 60 | 104.771 | 45,0 | 5.460 | 9,5 |
| 80 | 104.771 | 45,5 | 5.520 | 12,6 |
| 100 | 104.692 | 45,5 | 5.520 | 15,8 |

| cruz./mut. | custo mediano | geração do melhor | avaliações até o melhor | tempo (s) |
|---|---|---|---|---|
| 0,0/1,0 | 105.044 | 37,0 | 4.500 | 7,4 |
| 0,1/0,9 | 106.120 | 38,0 | 4.620 | 7,3 |
| 0,3/0,7 | 105.113 | 39,0 | 4.740 | 6,8 |
| 0,5/0,5 | 109.242 | 39,0 | 4.740 | 6,6 |
| 0,7/0,3 | 109.202 | 39,0 | 4.740 | 6,1 |
| 0,9/0,1 | 111.098 | 39,0 | 4.740 | 6,1 |

Em resumo: população 10 e de 5 a 10 gerações deixam o custo final bem mais alto nas duas consultas. Na C6, população 20 e 20 gerações ainda ficam cerca de 10% acima. A partir de 40 gerações o custo mediano praticamente para de cair. Nas taxas, cruzamento 0,0 e 0,3 deram os menores custos medianos nas duas consultas.

## Limitações a declarar

- O ganho é medido em **custo estimado** pelo modelo de custo, não em tempo de execução (o TCC não converte a álgebra de volta para SQL). É o mesmo critério que otimizadores reais usam para comparar planos sem executá-los; o Objetivo 3 mostra o quanto as estimativas de cardinalidade erram.
- A verificação por execução usa bancos pequenos gerados aleatoriamente: ela pode deixar passar um erro que só apareça em dados específicos. O teste de mutação mede essa capacidade de detecção.
