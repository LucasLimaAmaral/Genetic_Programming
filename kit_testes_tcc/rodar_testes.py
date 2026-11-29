#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rodar_testes.py — bateria de testes do TCC (otimizador de álgebra relacional por PG/DEAP)
sobre o banco de e-commerce gerado pelo populate_ecommerce_db.py.

O QUE ESTE SCRIPT FAZ
---------------------
Roda, em ordem, uma etapa para cada objetivo específico do TCC e grava tudo em
resultados/ (ou resultados_rapido/ com --rapido):

  etapa         objetivo   o que mede                                        arquivo
  ───────────── ────────── ───────────────────────────────────────────────── ─────────────────
  ambiente      —          hardware, versões, SHA-256 do sistema testado       ambiente.json
  catalogo      3          n_r e V(A,r) do PostgreSQL (pg_class, pg_stats)     catalogo_ecommerce.json
  conversor     1          SQL → árvore; validade; tempo; JOIN ≡ vírgulas      conversor.json
  regras        2          regras como operadores; teste de cada regra         regras.json
  custo         3          fórmulas do modelo; estimativas × contagens reais   custo.json
  comparacao    5          original × PG × heurística (+ PD, encosta, aleat.)  comparacao.json
  verificacao   4          reverificação e teste de mutação da verificação     verificacao.json
  parametros    6          população, gerações, taxas de cruzamento/mutação    parametros.json
  relatorio     —          RELATORIO.md + CSV + figuras                        RELATORIO.md
  pacote        —          junta tudo num .zip para enviar                     resultados_tcc.zip

O log completo, com cada execução e cada número, fica em resultados/log.txt.
A tela mostra o mesmo log sem os detalhes miúdos (use --detalhado para ver tudo).

Se a bateria parar no meio, rode o mesmo comando de novo: o que já terminou é pulado.

USO
---
  python rodar_testes.py --dbname loja --user postgres --password SENHA --rapido     # ~10 min
  python rodar_testes.py --dbname loja --user postgres --password SENHA              # completa
  python rodar_testes.py ... --etapas comparacao,relatorio --refazer                 # refaz etapas
  python rodar_testes.py --sem-banco --catalogo catalogo.json --rapido               # sem PostgreSQL
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
import zipfile

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)

from kit.comum import Arquivos, Registro, avisar_python_antigo, num  # noqa: E402

ETAPAS = ["ambiente", "catalogo", "conversor", "regras", "custo", "comparacao", "verificacao",
          "parametros", "relatorio", "pacote"]
ARQUIVO = {"ambiente": "ambiente.json", "catalogo": "catalogo_ecommerce.json", "conversor": "conversor.json",
           "regras": "regras.json", "custo": "custo.json", "comparacao": "comparacao.json",
           "verificacao": "verificacao.json", "parametros": "parametros.json"}
# etapas que não podem falhar: sem elas as outras não têm o que medir
ESSENCIAIS = {"ambiente", "catalogo"}


def argumentos():
    ap = argparse.ArgumentParser(description="Bateria de testes do TCC (banco de e-commerce).",
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    g = ap.add_argument_group("conexão com o PostgreSQL")
    g.add_argument("--host", default="localhost")
    g.add_argument("--port", type=int, default=5432)
    g.add_argument("--dbname", default="loja")
    g.add_argument("--user", default="postgres")
    g.add_argument("--password", default=os.environ.get("PGPASSWORD", ""))
    g.add_argument("--timeout", type=int, default=600, help="tempo máximo de cada contagem SQL, em segundos")
    g.add_argument("--sem-banco", action="store_true",
                   help="roda sem PostgreSQL (exige --catalogo; a parte de contagens reais é pulada)")
    g.add_argument("--catalogo", help="usar este catálogo JSON em vez de lê-lo do banco")
    b = ap.add_argument_group("bateria")
    b.add_argument("--etapas", default=",".join(ETAPAS), help="lista separada por vírgulas")
    b.add_argument("--refazer", action="store_true", help="apaga o resultado das etapas pedidas e refaz")
    b.add_argument("--rapido", action="store_true", help="versão curta, só para conferir se tudo funciona")
    b.add_argument("--detalhado", action="store_true", help="mostra na tela também os detalhes (o log.txt sempre tem)")
    b.add_argument("--sistema", default=os.path.join(AQUI, "sistema"),
                   help="pasta com o sql2ra.py e o otimizador_ra.py a testar")
    b.add_argument("--saida", help="pasta dos resultados (padrão: resultados/ ou resultados_rapido/)")
    b.add_argument("--populate", default="", help="parâmetros usados no populate_ecommerce_db.py (texto livre, vai para o TCC)")
    a = ap.parse_args()
    a.pasta_kit = AQUI
    a.saida = a.saida or os.path.join(AQUI, "resultados_rapido" if a.rapido else "resultados")
    if a.sem_banco and not a.catalogo and not os.path.exists(os.path.join(a.saida, "catalogo_ecommerce.json")):
        ap.error("--sem-banco precisa de --catalogo ARQUIVO.json (ou de um catálogo já gravado na pasta de resultados)")
    return a


def etapa_pacote(ctx):
    reg, arq = ctx.reg, ctx.arq
    reg.secao("pacote", None, "Junta resultados, log, ficha do ambiente e consultas num único .zip.")
    nome = os.path.join(AQUI, "resultados_tcc_rapido.zip" if ctx.args.rapido else "resultados_tcc.zip")
    with zipfile.ZipFile(nome, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(os.listdir(arq.pasta)):
            if not f.endswith(".tmp"):
                z.write(os.path.join(arq.pasta, f), f)
        for extra in ("ficha_ambiente.txt", "consultas.py"):
            p = os.path.join(AQUI, extra)
            if os.path.exists(p):
                z.write(p, extra)
    reg.ok(f"pacote gravado em {nome} — é este arquivo que deve ser enviado")


def main():
    avisar_python_antigo()
    # No Windows, com a saída redirecionada, o console pode não ter σ, ⋈, ✓...: troca por "?"
    # em vez de parar com erro. O log.txt é sempre gravado em UTF-8, com todos os símbolos.
    for fluxo in (sys.stdout, sys.stderr):
        try:
            fluxo.reconfigure(errors="replace")
        except Exception:
            pass
    args = argumentos()
    reg = Registro(args.saida, args.detalhado)
    arq = Arquivos(args.saida)
    pedidas = [e.strip() for e in args.etapas.split(",") if e.strip()]
    for e in pedidas:
        if e not in ETAPAS:
            raise SystemExit(f"etapa desconhecida: {e} (opções: {', '.join(ETAPAS)})")

    reg.secao("início da bateria", None,
              f"etapas: {', '.join(pedidas)}\n"
              f"modo: {'RÁPIDO (só para conferir o funcionamento)' if args.rapido else 'COMPLETO'}\n"
              f"resultados em: {args.saida}")

    # 1) sistema testado
    from kit.sistema import Sistema
    sis = Sistema(args.sistema, reg)

    # 2) banco
    db = None
    if not args.sem_banco:
        from kit.banco import Banco
        db = Banco(args, reg)
    else:
        reg.aviso("rodando sem PostgreSQL: as contagens reais (etapa custo) e a leitura do catálogo ficam de fora")

    from kit import etapas as E
    from kit import relatorio as R
    ctx = E.Ctx(args, reg, arq, sis, db)
    funcoes = {"ambiente": E.etapa_ambiente, "catalogo": E.etapa_catalogo, "conversor": E.etapa_conversor,
               "regras": E.etapa_regras, "custo": E.etapa_custo, "comparacao": E.etapa_comparacao,
               "verificacao": E.etapa_verificacao, "parametros": E.etapa_parametros,
               "relatorio": R.gerar, "pacote": etapa_pacote}
    t_total = time.perf_counter()
    resumo = []
    for e in pedidas:
        a = ARQUIVO.get(e)
        if args.refazer and a:
            arq.apagar(a)
            reg.aviso(f"--refazer: resultado anterior da etapa {e} apagado")
        elif a and arq.existe(a) and e in ("ambiente", "catalogo", "conversor", "regras"):
            reg.passo(f"etapa {e}: já concluída antes ({a} existe) — pulada. Use --refazer para refazer.")
            resumo.append((e, "pulada (já feita)", 0))
            continue
        t = time.perf_counter()
        try:
            funcoes[e](ctx)
            resumo.append((e, "ok", time.perf_counter() - t))
        except SystemExit:
            raise
        except Exception:
            reg.erro(f"ERRO na etapa {e}:")
            for l in traceback.format_exc().splitlines():
                reg.detalhe(l)
            print(traceback.format_exc(), file=sys.stderr)
            resumo.append((e, "ERRO (ver log.txt)", time.perf_counter() - t))
            if e in ESSENCIAIS:
                raise SystemExit(f"a etapa {e} é necessária para as outras; corrija o erro e rode de novo")
            if db is not None:
                db.reconectar()
        reg.passo(f"etapa {e} terminada em {num(time.perf_counter() - t, 0)} s")

    reg.secao("fim da bateria")
    reg.tabela(["etapa", "situação", "tempo (s)"], [[e, s, num(t, 0)] for e, s, t in resumo])
    reg.resultado(f"tempo total: {num((time.perf_counter() - t_total) / 60, 1)} min; log completo em {reg.arquivo}")


if __name__ == "__main__":
    main()
