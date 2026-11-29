# -*- coding: utf-8 -*-
"""
relatorio.py — junta os JSON das etapas em resultados/RELATORIO.md (tabelas prontas para o
capítulo de resultados, organizadas pelos objetivos específicos do TCC), em CSV (para fazer
gráficos em outra ferramenta) e, se o matplotlib estiver instalado, em figuras PNG.

Nenhum número novo é calculado aqui: tudo vem dos JSON gravados pelas etapas.
"""
from __future__ import annotations

import csv
import os
import statistics as st

from .comum import fmt_p, num, pct, txt_razao

NOME_FORMA = {"join": "JOIN", "virgulas": "vírgulas"}


def _md_tabela(cab, linhas):
    out = ["| " + " | ".join(cab) + " |", "|" + "|".join("---" for _ in cab) + "|"]
    out += ["| " + " | ".join("" if c is None else str(c) for c in l) + " |" for l in linhas]
    return "\n".join(out)


def _csv(arq, nome, cab, linhas):
    with open(arq.caminho(nome), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(cab)
        w.writerows(linhas)


def gerar(ctx):
    reg, arq = ctx.reg, ctx.arq
    reg.secao("relatorio", "consolidar os resultados por objetivo",
              "Lê os JSON das etapas e escreve RELATORIO.md, tabelas CSV e figuras (se houver matplotlib).")
    amb = arq.carregar("ambiente.json") or {}
    md = ["# Resultados da bateria de testes do otimizador", ""]
    md.append(f"Gerado em {amb.get('data', '?')} — kit {amb.get('versao_kit', '?')} — "
              f"{'BATERIA RÁPIDA (só conferência; não usar no TCC)' if amb.get('modo_rapido') else 'bateria completa'}.")
    md.append("")
    md.append(f"Ambiente: {amb.get('cpu', '?')}, {amb.get('memoria_gb', '?')} GB; {amb.get('so', '?')}; "
              f"Python {amb.get('python', '?')}; DEAP {amb.get('deap', '?')}; "
              f"{(amb.get('postgres_versao') or 'sem PostgreSQL').split(',')[0]}.")
    for a, h in (amb.get("hash_sistema") or {}).items():
        md.append(f"- `{a}` SHA-256 `{h}`")
    md.append("")

    # ── Objetivo 1 ──────────────────────────────────────────────────────────────────────
    conv = arq.carregar("conversor.json")
    if conv:
        md += ["## Objetivo 1 — Conversor SQL → álgebra relacional", ""]
        cs = conv["consultas"]
        ok = sum(1 for x in cs if x.get("convertida"))
        val = sum(1 for x in cs if x.get("valida_no_catalogo"))
        md.append(f"{ok} de {len(cs)} consultas convertidas; {val} com todas as referências de atributo válidas "
                  f"no catálogo. Tempo mediano de conversão: "
                  f"{num(st.median(x['tempo_ms_mediana'] for x in cs if x.get('convertida')), 2)} ms.")
        md.append("")
        lin = [[x["id"], x["forma"], x["estrutura"].get("nos"), x["estrutura"].get("produtos_cartesianos"),
                x["estrutura"].get("juncoes"), x["estrutura"].get("selecoes"), num(x["tempo_ms_mediana"], 2)]
               for x in cs if x.get("convertida") and x["id"].startswith("Q")]
        md.append(_md_tabela(["consulta", "forma", "nós", "×", "⋈", "σ", "tempo (ms)"], lin))
        _csv(arq, "tab_conversor.csv", ["consulta", "forma", "nos", "produtos", "juncoes", "selecoes", "tempo_ms"],
             [[x["id"], x["forma"], x["estrutura"].get("nos"), x["estrutura"].get("produtos_cartesianos"),
               x["estrutura"].get("juncoes"), x["estrutura"].get("selecoes"), x["tempo_ms_mediana"]]
              for x in cs if x.get("convertida")])
        eq = conv.get("equivalencia_join_virgulas", [])
        if eq:
            md += ["", f"Equivalência das traduções JOIN × vírgulas, por execução: "
                       f"{sum(x['equivalentes'] for x in eq)} de {len(eq)} consultas deram o mesmo resultado em todos os bancos.", ""]
            md.append(_md_tabela(["consulta", "equivalentes", "bancos", "com resultado"],
                                 [[x["id"], "sim" if x["equivalentes"] else "NÃO", x["bancos"], x["nao_vazios"]] for x in eq]))
        md.append("")

    # ── Objetivo 2 ──────────────────────────────────────────────────────────────────────
    reg_ = arq.carregar("regras.json")
    if reg_:
        md += ["## Objetivo 2 — Regras de equivalência como operadores genéticos", ""]
        md.append(f"{len(reg_['regras'])} funções de regras; aptidão com pesos {reg_.get('pesos_aptidao')} "
                  f"(custo estimado, nº de nós). Teste por execução: "
                  f"**{'nenhuma falha' if reg_['ok'] else str(reg_['falhas']) + ' falha(s)'}** em "
                  f"{num(reg_['total_reescritas'])} reescritas verificadas.")
        b = reg_.get("bancos_verificacao")
        if b:
            md.append(f"Bancos usados: {num(b['testes'])}, dos quais {pct(b['nao_vazios'] / b['testes'], 0)} com resultado não vazio.")
        md.append("")
        md.append(_md_tabela(["regra", "reescritas verificadas"],
                             [[n, num(q)] for n, q in sorted(reg_["uso_por_regra"].items(), key=lambda x: -x[1])]))
        _csv(arq, "tab_regras.csv", ["regra", "reescritas_verificadas"], sorted(reg_["uso_por_regra"].items()))
        md.append("")

    # ── Objetivo 3 ──────────────────────────────────────────────────────────────────────
    cu = arq.carregar("custo.json")
    if cu:
        md += ["## Objetivo 3 — Modelo de custo com estatísticas do catálogo", ""]
        ex = cu.get("exemplo") or {}
        for forma, e in ex.items():
            md.append(f"**Q1, forma {forma}** — custo total {num(e['resumo']['custo'])} acessos a bloco")
            md.append("")
            md.append(_md_tabela(["operador", "tuplas", "blocos", "custo do nó", "fórmula"],
                                 [["&nbsp;" * 2 * x["profundidade"] + x["operador"], num(x["tuplas"]), num(x["blocos"]),
                                   num(x["custo_local"]), x["formula"]] for x in sorted(e["operadores"], key=lambda x: x.get("pre_ordem", 0))]))
            md.append("")
        rq = cu.get("resumo_q_erro")
        if rq:
            md.append("Estimativas × contagens reais (q-erro = max(est/real, real/est); 1 = exata):")
            md.append("")
            md.append(_md_tabela(["o que foi estimado", "casos", "q-erro mediano", "3º quartil", "máximo"],
                                 [[n, r["n"], num(r.get("mediana"), 2), num(r.get("q3"), 2), num(r.get("max"), 2)]
                                  for n, r in (("filtros sobre uma tabela", rq["filtros"]),
                                               ("junções de duas tabelas", rq["juncoes"]),
                                               ("resultado da consulta", rq["resultado"])) if r.get("n")]))
            linhas = []
            for c in cu["consultas"]:
                for f in c.get("filtros", []):
                    linhas.append([c["id"], "filtro", f["filtro"], f["estimado"], f["real"], f["q_erro"]])
                for j in c.get("juncoes", []):
                    linhas.append([c["id"], "juncao", j["juncao"], j["estimado"], j["real"], j["q_erro"]])
                r = c.get("resultado", {})
                linhas.append([c["id"], "resultado", "consulta inteira", r.get("estimado"), r.get("real"), r.get("q_erro")])
            _csv(arq, "tab_estimativas.csv", ["consulta", "tipo", "o_que", "estimado", "real", "q_erro"], linhas)
            md.append("")

    # ── Objetivo 5 ──────────────────────────────────────────────────────────────────────
    comp = arq.carregar("comparacao.json")
    if comp and comp.get("analise"):
        an = comp["analise"]
        md += ["## Objetivo 5 — Original × PG (JOIN e vírgulas) e PG × heurística clássica", ""]
        P = an["por_item"]
        md.append(_md_tabela(["consulta", "forma", "original", "PG mediana [mín–máx]", "heurística", "PD+encosta",
                              "melhor conhecido", "original ÷ PG", "PG ÷ heurística", "PG ÷ melhor", "sucesso da PG"],
                             [[p["id"], p["forma"], num(p["original"]),
                               f"{num(p['gp_mediana'])} [{num(p['gp_min'])}–{num(p['gp_max'])}]", num(p["heuristica"]),
                               num(p["pd"]), num(p["melhor_conhecido"]), txt_razao(p["original"], p["gp_mediana"]),
                               num(p["gp_mediana"] / p["heuristica"], 3) if p["heuristica"] else "—",
                               num(p["gp_razao_melhor"], 3), pct(p["gp_taxa_sucesso"], 0)] for p in P]))
        _csv(arq, "tab_comparacao.csv", list(P[0].keys()), [list(p.values()) for p in P])
        md += ["", "Testes de Wilcoxon pareados (bilaterais, exatos, sobre log do custo):", ""]
        md.append(_md_tabela(["comparação", "pares", "1º melhor", "empates", "2º melhor", "p", "conclusão"],
                             [[n.replace("_", " "), t["n_pares"], t["a_melhor"], t["empates"], t["b_melhor"],
                               fmt_p(t["p"]), t["conclusao"]] for n, t in an["testes"].items()]))
        gm = an["medias_geometricas"]
        md += ["", f"Médias geométricas: original/PG = {num(gm['orig_sobre_pg'], 1)}×; "
                   f"heurística/PG = {num(gm['heur_sobre_pg'], 3)}; PG/melhor conhecido = {num(gm['pg_sobre_melhor'], 3)}.", ""]
        # decomposição da consulta mais ilustrativa: maior razão original/PG
        x = max(comp["itens"], key=lambda i: i["resumo_orig"]["custo"] / max(i["gp_resumo"]["mediana"], 1))
        md.append(f"Consulta com maior ganho: **{x['id']} ({x['forma']})**. Original × melhor da PG:")
        md.append("")
        ro, rg = x["resumo_orig"], x["gp_melhor"]["resumo"]
        md.append(_md_tabela(["medida", "original", "PG"],
                             [["custo", num(ro["custo"]), num(rg["custo"])],
                              ["produtos cartesianos", ro["produtos_cartesianos"], rg["produtos_cartesianos"]],
                              ["junções", ro["juncoes"], rg["juncoes"]],
                              ["maior resultado intermediário (tuplas)", num(ro["maior_intermediario"]), num(rg["maior_intermediario"])],
                              ["soma das tuplas intermediárias", num(ro["tuplas_intermediarias"]), num(rg["tuplas_intermediarias"])],
                              ["condições direto nas tabelas", f"{ro['condicoes_sobre_relacoes_base']}/{ro['condicoes_total']}",
                               f"{rg['condicoes_sobre_relacoes_base']}/{rg['condicoes_total']}"]]))
        md += ["", "```", x["gp_melhor"]["arvore"], "```", ""]

    # ── Objetivo 4 ──────────────────────────────────────────────────────────────────────
    ve = arq.carregar("verificacao.json")
    if ve:
        md += ["## Objetivo 4 — Verificação por execução em bancos aleatórios", ""]
        d = ve.get("dentro_da_pg")
        if d:
            md.append(f"Dentro da PG: {d['confirmadas']} de {d['execucoes']} execuções confirmadas "
                      f"({d['bancos_por_execucao']} bancos cada; mediana de "
                      f"{pct(d['fracao_nao_vazios'].get('mediana', 0), 0)} dos bancos com resultado não vazio).")
        rv = ve.get("reverificacao", [])
        if rv:
            md.append(f"Reverificação independente: {sum(x['ok'] for x in rv)} de {len(rv)} expressões "
                      f"(PG, heurística e PD) confirmadas em {rv[0]['bancos']} novos bancos cada.")
        pt = ve.get("mutantes_por_tipo", {})
        if pt:
            md += ["", "Teste de mutação (expressões erradas de propósito):", ""]
            md.append(_md_tabela(["tipo de erro", "mutantes", "detectados (gerador dirigido)", "detectados (gerador ingênuo)"],
                                 [[t, v["total"], f"{v['dirigido']} ({pct(v['dirigido'] / v['total'], 0)})",
                                   f"{v['ingenuo']} ({pct(v['ingenuo'] / v['total'], 0)})"] for t, v in sorted(pt.items())]))
            _csv(arq, "tab_mutantes.csv", ["tipo", "total", "detectados_dirigido", "detectados_ingenuo"],
                 [[t, v["total"], v["dirigido"], v["ingenuo"]] for t, v in sorted(pt.items())])
        md.append("")

    # ── Objetivo 6 ──────────────────────────────────────────────────────────────────────
    pa = arq.carregar("parametros.json")
    if pa:
        md += ["## Objetivo 6 — Influência dos parâmetros", ""]
        linhas_csv = []
        for chave, R in pa["consultas"].items():
            md.append(f"**{chave.replace('_', ' ')}** — original {num(R.get('custo_original'))}; "
                      f"melhor conhecido {num(R.get('melhor_conhecido'))}")
            md.append("")
            for nome, grade in R["grades"].items():
                if not grade or "resumo" not in grade[0]:
                    continue
                lin = []
                for c in grade:
                    r = c["resumo"]
                    v = c["valor"]
                    vt = f"{num(v[0], 1)}/{num(v[1], 1)}" if isinstance(v, list) else v
                    lin.append([vt, num(r["custo"]["mediana"]), num(r["razao_mediana_melhor"], 3), pct(r["taxa_sucesso"], 0),
                                num(r["geracao_do_melhor"], 1), num(r["avaliacoes_ate_melhor"]), num(r["tempo_s"], 1)])
                    linhas_csv.append([chave, nome, vt, r["custo"]["mediana"], r["razao_mediana_melhor"], r["taxa_sucesso"],
                                       r["geracao_do_melhor"], r["geracao_95"], r["avaliacoes_ate_melhor"],
                                       r["avaliacoes_total"], r["tempo_s"]])
                md.append(_md_tabela([{"populacao": "população", "geracoes": "gerações", "operadores": "cruz./mut."}[nome],
                                      "custo mediano", "÷ melhor", "sucesso", "geração do melhor", "avaliações até o melhor",
                                      "tempo (s)"], lin))
                md.append("")
        _csv(arq, "tab_parametros.csv", ["consulta", "parametro", "valor", "custo_mediano", "razao_melhor", "taxa_sucesso",
                                         "geracao_melhor", "geracao_95", "aval_ate_melhor", "aval_total", "tempo_s"], linhas_csv)

    md += ["## Limitações a declarar", "",
           "- O ganho é medido em **custo estimado** pelo modelo de custo, não em tempo de execução "
           "(o TCC não converte a álgebra de volta para SQL). É o mesmo critério que otimizadores reais usam para "
           "comparar planos sem executá-los; a etapa de custo mostra o quanto as estimativas de cardinalidade erram.",
           "- A verificação por execução usa bancos pequenos gerados aleatoriamente: ela pode deixar passar um erro "
           "que só apareça em dados específicos. O teste de mutação mede essa capacidade de detecção.",
           "- 'Melhor conhecido' não é prova de ótimo: é o menor custo encontrado por todos os métodos.", ""]
    arq.salvar_texto("RELATORIO.md", "\n".join(md))
    reg.ok(f"RELATORIO.md e tabelas CSV gravados em {arq.pasta}")
    _figuras(ctx, comp, pa)


def _figuras(ctx, comp, pa):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        ctx.reg.aviso("matplotlib não instalado: figuras não geradas (os CSV têm os dados). pip install matplotlib")
        return
    arq, n = ctx.arq, 0
    if comp and comp.get("itens"):
        for ident in ("Q3", "Q7"):
            its = [x for x in comp["itens"] if x["id"] == ident]
            if not its:
                continue
            fig, ax = plt.subplots(figsize=(6.5, 4))
            for x in its:
                for k, d in enumerate(x["gp"]):
                    ax.plot(d["min_por_geracao"], color="C0" if x["forma"] == "join" else "C1", alpha=0.5, lw=1,
                            label=(f"PG partindo de {NOME_FORMA[x['forma']]}" if k == 0 else None))
                if x["heuristica"].get("custo"):
                    ax.axhline(x["heuristica"]["custo"], color="k", ls="--", lw=1,
                               label="heurística" if x["forma"] == "join" else None)
            ax.set_yscale("log")
            ax.set_xlabel("geração")
            ax.set_ylabel("melhor custo estimado (acessos a bloco)")
            ax.set_title(f"Convergência da PG — {ident}")
            ax.legend()
            fig.tight_layout()
            fig.savefig(arq.caminho(f"fig_convergencia_{ident}.png"), dpi=150)
            plt.close(fig)
            n += 1
    if pa:
        for chave, R in pa["consultas"].items():
            g = R["grades"].get("geracoes")
            if not g:
                continue
            fig, ax = plt.subplots(figsize=(6.5, 4))
            curvas = [d["min_por_geracao"] for d in g[-1]["execucoes"]]
            L = min(len(c) for c in curvas)
            med = [st.median(c[i] for c in curvas) for i in range(L)]
            for c in curvas:
                ax.plot(c[:L], color="C0", alpha=0.25, lw=1)
            ax.plot(med, color="C0", lw=2, label="mediana das sementes")
            ax.axhline(R["melhor_conhecido"], color="k", ls="--", lw=1, label="melhor conhecido")
            ax.set_yscale("log")
            ax.set_xlabel("geração")
            ax.set_ylabel("melhor custo estimado")
            ax.set_title(f"Convergência — {chave.replace('_virgulas', ' (vírgulas)').replace('_join', ' (JOIN)')}")
            ax.legend()
            fig.tight_layout()
            fig.savefig(arq.caminho(f"fig_geracoes_{chave}.png"), dpi=150)
            plt.close(fig)
            n += 1
    ctx.reg.ok(f"{n} figuras PNG gravadas")
