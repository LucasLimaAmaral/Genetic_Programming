# -*- coding: utf-8 -*-
"""
etapas.py — as etapas da bateria, uma função por etapa, na ordem em que rodam.

Cada etapa:
  1. abre uma seção no log dizendo QUAL OBJETIVO DO TCC ela atende e COMO mede;
  2. executa os testes, registrando no log cada execução com seus parâmetros e números;
  3. grava os dados brutos em resultados/<etapa>.json (é deles que sai o RELATORIO.md);
  4. fecha com uma tabela-resumo no log.

Se a bateria for interrompida, rodar de novo continua de onde parou: cada etapa grava
o progresso item a item e pula o que já está no JSON.

Mapa etapa → objetivo específico do TCC
  conversor    (1) conversor SQL → álgebra relacional que produz a árvore inicial
  regras       (2) PG com DEAP cujos operadores são regras de equivalência
  custo        (3) aptidão = modelo de custo com estatísticas do catálogo
  comparacao   (5) original × PG (JOIN e vírgulas) e PG × heurística clássica
  verificacao  (4) mesmas respostas, por execução em bancos aleatórios
  parametros   (6) população, gerações, taxas de cruzamento e mutação
"""
from __future__ import annotations

import copy
import io
import json
import os
import platform
import random
import re
import statistics as st
import sys
import time
import traceback
from collections import Counter

from .comum import agora, num, pct, txt_razao
from .medidas import (convergencia, decompor, frase_resumo, media_geometrica, q_erro, resumo,
                      tabela_operadores, wilcoxon)
from .referencias import (HeuristicaNaoAplica, busca_aleatoria, heuristica_classica,
                          programacao_dinamica, subida_de_encosta)

VERSAO_KIT = "2.0 (21/11/2026)"


# ════════════════════════════════════════════════════════════════════════════════════
# Contexto e configuração
# ════════════════════════════════════════════════════════════════════════════════════

class Config:
    """Tamanho dos testes. O modo --rapido existe só para conferir se tudo funciona
    (uns 5 a 10 minutos); os números do TCC devem vir da bateria completa."""

    def __init__(self, rapido):
        self.rapido = rapido
        self.sementes_gp = list(range(1, (2 if rapido else 10) + 1))
        self.ga_kw = dict(geracoes=10, populacao=20, filhos_por_geracao=40) if rapido else {}
        self.testes_verif_gp = 40 if rapido else 80          # bancos por execução da PG
        self.testes_verif_extra = 60 if rapido else 200      # reverificação independente
        self.testes_mutantes = 40 if rapido else 80
        self.passos_regras = 30 if rapido else 120
        self.sementes_aleatoria = 2 if rapido else 5
        self.repeticoes_tempo = 5 if rapido else 30          # p/ medir o tempo do conversor
        self.sementes_param = list(range(1, (2 if rapido else 8) + 1))
        self.grade_populacao = [10, 30] if rapido else [10, 20, 40, 60, 100, 150]
        self.grade_geracoes = [5, 10, 20] if rapido else [5, 10, 20, 40, 60, 80, 100]
        self.grade_operadores = ([[0.3, 0.7], [0.7, 0.3]] if rapido else
                                 [[0.0, 1.0], [0.1, 0.9], [0.3, 0.7], [0.5, 0.5], [0.7, 0.3], [0.9, 0.1]])

    def como_dict(self):
        return {k: v for k, v in self.__dict__.items()}


class Ctx:
    def __init__(self, args, reg, arq, sis, db):
        self.args, self.reg, self.arq, self.sis, self.db = args, reg, arq, sis, db
        self.S, self.O = sis.S, sis.O
        self.cfg = Config(args.rapido)
        self._cat = None

    @property
    def cat(self):
        if self._cat is None:
            d = self.arq.carregar("catalogo_ecommerce.json")
            if d is None and self.args.catalogo:          # --catalogo dado e etapa catalogo não rodada
                with open(self.args.catalogo, encoding="utf-8") as f:
                    d = json.load(f)
                self.reg.aviso(f"usando o catálogo de {self.args.catalogo} (a etapa 'catalogo' não foi rodada)")
            if d is None:
                raise SystemExit("Rode antes a etapa 'catalogo' (ou passe --catalogo ARQUIVO.json).")
            self._cat = self.O.Catalogo.de_dict(d)
        return self._cat

    def precisa_banco(self, etapa):
        if self.db is None:
            self.reg.aviso(f"a etapa '{etapa}' precisa do PostgreSQL, mas a bateria está rodando sem banco "
                           f"(--sem-banco). Etapa pulada.")
            return True
        return False


def _consultas_ref():
    from consultas import CONSULTAS, FORMAS, sql
    return [(c, f, sql(c, f)) for c in CONSULTAS for f in FORMAS]


def _geracoes(ctx):
    return ctx.cfg.ga_kw.get("geracoes", 40), ctx.cfg.ga_kw.get("populacao", 60)


# ════════════════════════════════════════════════════════════════════════════════════
# 0. Ambiente
# ════════════════════════════════════════════════════════════════════════════════════

def _memoria_gb():
    try:
        if sys.platform == "win32":
            import ctypes

            class M(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = M()
            m.dwLength = ctypes.sizeof(M)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.ullTotalPhys / 2 ** 30, 1)
        if sys.platform == "darwin":
            import subprocess
            return round(int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) / 2 ** 30, 1)
        with open("/proc/meminfo") as f:
            return round(int(f.readline().split()[1]) / 2 ** 20, 1)
    except Exception:
        return None


def _cpu():
    try:
        if sys.platform == "win32":
            import winreg
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        if sys.platform == "darwin":
            import subprocess
            return subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"]).decode().strip()
        with open("/proc/cpuinfo") as f:
            for l in f:
                if l.startswith("model name"):
                    return l.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor()


def etapa_ambiente(ctx):
    reg = ctx.reg
    reg.secao("ambiente", "registro do ambiente de execução (seção 4.9 do TCC)",
              "Anota hardware, sistema operacional, versões de Python, DEAP e PostgreSQL, e o\n"
              "SHA-256 dos arquivos do sistema testado. Nada é medido aqui.")
    try:
        import deap
        v_deap = getattr(deap, "__version__", "?")
    except Exception as e:
        v_deap = f"não importou: {e}"
    if "shim" in str(v_deap):
        reg.aviso("o DEAP carregado NÃO é o oficial (substituto de teste). Instale o real: pip install deap")
    ficha = {}
    arq = os.path.join(ctx.args.pasta_kit, "ficha_ambiente.txt")
    if os.path.exists(arq):
        with open(arq, encoding="utf-8") as f:
            for l in f:
                if ":" in l and not l.strip().startswith("#"):
                    k, v = l.split(":", 1)
                    if v.strip():
                        ficha[k.strip()] = v.strip()
    amb = {"data": agora(), "versao_kit": VERSAO_KIT, "so": platform.platform(), "python": sys.version.split()[0],
           "deap": v_deap, "cpu": _cpu(), "nucleos_logicos": os.cpu_count(), "memoria_gb": _memoria_gb(),
           "hash_sistema": ctx.sis.hash, "pasta_sistema": ctx.sis.pasta, "ficha_preenchida": ficha,
           "modo_rapido": ctx.args.rapido, "configuracao": ctx.cfg.como_dict(),
           "parametros_populate": ctx.args.populate}
    if ctx.db is not None:
        amb.update({
            "postgres_versao": ctx.db.valor("SELECT version()"),
            "postgres_block_size": ctx.db.valor("SELECT current_setting('block_size')"),
            "postgres_default_statistics_target": ctx.db.valor("SELECT current_setting('default_statistics_target')"),
            "tamanho_banco": ctx.db.valor("SELECT pg_size_pretty(pg_database_size(current_database()))")})
    ctx.arq.salvar("ambiente.json", amb)
    reg.resultado(f"CPU: {amb['cpu']} ({amb['nucleos_logicos']} núcleos lógicos), memória {amb['memoria_gb']} GB")
    reg.resultado(f"SO: {amb['so']}; Python {amb['python']}; DEAP {v_deap}")
    if ctx.db is not None:
        reg.resultado(f"PostgreSQL: {amb['postgres_versao'].split(',')[0]}; banco com {amb['tamanho_banco']}; "
                      f"bloco de {amb['postgres_block_size']} bytes")
    if not ficha:
        reg.aviso("ficha_ambiente.txt está vazia: preencha-a (ela vai para o TCC junto com os resultados)")
    reg.resultado("configuração da bateria: " + ("RÁPIDA (só para conferir o funcionamento)" if ctx.args.rapido
                                                 else "COMPLETA"))
    reg.detalhe(json.dumps(ctx.cfg.como_dict(), ensure_ascii=False))


# ════════════════════════════════════════════════════════════════════════════════════
# 0. Catálogo
# ════════════════════════════════════════════════════════════════════════════════════

# Mesma consulta do gerar_catalogo_postgres.sql (schema public)
SQL_CATALOGO = """
WITH rel AS (
  SELECT c.oid, c.relname, c.relkind,
         CASE WHEN c.relkind = 'p' THEN
                (SELECT COALESCE(SUM(GREATEST(p.reltuples, 0)), 0)
                 FROM pg_inherits i JOIN pg_class p ON p.oid = i.inhrelid WHERE i.inhparent = c.oid)
              ELSE GREATEST(c.reltuples, 0) END AS n
  FROM pg_class c JOIN pg_namespace ns ON ns.oid = c.relnamespace
  WHERE ns.nspname = 'public' AND c.relkind IN ('r', 'p', 'm') AND NOT c.relispartition
),
col AS (
  SELECT r.relname, r.n, a.attnum, a.attname,
         CASE WHEN s.n_distinct IS NULL THEN r.n WHEN s.n_distinct >= 0 THEN s.n_distinct
              ELSE -s.n_distinct * r.n END AS v,
         s.avg_width
  FROM rel r
  JOIN pg_attribute a ON a.attrelid = r.oid AND a.attnum > 0 AND NOT a.attisdropped
  LEFT JOIN pg_stats s ON s.schemaname = 'public' AND s.tablename = r.relname AND s.attname = a.attname
                      AND s.inherited = (r.relkind = 'p')
),
tab AS (
  SELECT relname, GREATEST(n, 1)::bigint AS linhas,
         json_object_agg(attname, GREATEST(1, ROUND(v))::bigint ORDER BY attnum) AS colunas
  FROM col GROUP BY relname, n
)
SELECT json_build_object(
  'bytes_por_atributo', (SELECT GREATEST(1, ROUND(AVG(avg_width)))::int FROM col),
  'tamanho_bloco', current_setting('block_size')::int,
  'tabelas', (SELECT json_object_agg(relname, json_build_object('linhas', linhas, 'colunas', colunas)
                                     ORDER BY relname) FROM tab))::text AS catalogo
"""


def etapa_catalogo(ctx):
    reg, arq = ctx.reg, ctx.arq
    reg.secao("catalogo", "estatísticas do catálogo usadas pela função de aptidão (objetivo 3)",
              "Roda ANALYZE e lê do PostgreSQL, para cada tabela, o nº de tuplas n_r (pg_class.reltuples)\n"
              "e, para cada coluna, o nº de valores distintos V(A,r) (pg_stats.n_distinct). São as\n"
              "únicas estatísticas que o modelo de custo usa. Também conta as linhas exatas, para\n"
              "mostrar quanto a estimativa do PostgreSQL difere da contagem real.")
    if ctx.args.catalogo:
        with open(ctx.args.catalogo, encoding="utf-8") as f:
            cat = json.load(f)
        cat["fonte"] = f"arquivo fornecido com --catalogo: {ctx.args.catalogo}"
        arq.salvar("catalogo_ecommerce.json", cat)
        reg.ok(f"catálogo copiado de {ctx.args.catalogo} ({len(cat['tabelas'])} tabelas); banco não consultado")
        return
    if ctx.precisa_banco("catalogo"):
        return
    reg.passo("ANALYZE no banco inteiro (atualiza pg_stats; pode levar alguns minutos)...")
    t = time.perf_counter()
    ctx.db.exec("ANALYZE")
    reg.resultado(f"ANALYZE concluído em {num(time.perf_counter() - t, 0)} s")
    reg.passo("lendo n_r e V(A,r) de pg_class/pg_stats (mesma consulta do gerar_catalogo_postgres.sql)")
    cat = json.loads(ctx.db.valor(SQL_CATALOGO))
    cat["fonte"] = "gerar_catalogo_postgres.sql: reltuples e n_distinct de pg_stats após ANALYZE"
    arq.salvar("catalogo_ecommerce.json", cat)
    reg.resultado(f"{len(cat['tabelas'])} tabelas; bloco de {cat['tamanho_bloco']} bytes; "
                  f"largura média de atributo {cat['bytes_por_atributo']} bytes (usada para converter tuplas em blocos)")
    reg.passo("contando as linhas exatas de cada tabela (count(*)) para comparar com n_r do catálogo")
    info, linhas_tab = {}, []
    for t in sorted(cat["tabelas"]):
        kind = ctx.db.valor("SELECT relkind FROM pg_class WHERE oid = %s::regclass", (f"public.{t}",))
        try:
            exato = int(ctx.db.valor(f"SELECT count(*) FROM public.{t}"))
        except Exception:
            exato = None
            ctx.db.reconectar()
        n_cat = cat["tabelas"][t]["linhas"]
        cols = cat["tabelas"][t]["colunas"]
        info[t] = {"tipo": {"r": "tabela", "m": "materialized view", "p": "particionada"}.get(kind, kind),
                   "linhas_catalogo": n_cat, "linhas_exatas": exato, "colunas": cols,
                   "tamanho_tabela": ctx.db.valor("SELECT pg_size_pretty(pg_table_size(%s::regclass))", (f"public.{t}",)),
                   "indices": [r[0] for r in ctx.db.linhas("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' "
                                                           "AND tablename = %s ORDER BY indexname", (t,))]}
        dif = None if not exato else abs(n_cat - exato) / exato
        linhas_tab.append([t, num(n_cat), num(exato), pct(dif), len(cols),
                           ", ".join(f"{c}={num(v)}" for c, v in list(cols.items())[:3])])
        reg.detalhe(f"{t}: V(A,r) = " + ", ".join(f"{c}: {num(v)}" for c, v in cols.items()))
    arq.salvar("estatisticas_banco.json", {"tabelas": info, "bytes_por_atributo": cat["bytes_por_atributo"],
                                           "tamanho_bloco": cat["tamanho_bloco"]})
    reg.tabela(["tabela", "n_r (catálogo)", "linhas exatas", "diferença", "colunas", "V(A,r) das 3 primeiras colunas"],
               linhas_tab, "Estatísticas lidas do PostgreSQL")


# ════════════════════════════════════════════════════════════════════════════════════
# 1. Conversor SQL → álgebra relacional
# ════════════════════════════════════════════════════════════════════════════════════

def etapa_conversor(ctx):
    from consultas import CONSULTAS, FORMAS, EXTRAS_REGRAS, consulta_cadeia, sql
    reg, S, O, cat = ctx.reg, ctx.S, ctx.O, ctx.cat
    reg.secao("conversor", "(1) implementar um conversor de SQL para álgebra relacional que produza a "
                           "árvore de consulta usada como ponto de partida",
              "Para cada consulta do TCC (Q1–Q8 e cadeias C2–C12, nas formas JOIN e vírgulas) e para as\n"
              "consultas extras (junções externas, subconsultas, conjuntos, HAVING...):\n"
              "  a) converte o SQL com sql2ra.sql_to_ra_tree e guarda expressão, árvore e LaTeX;\n"
              "  b) confere se toda referência de atributo da árvore existe no catálogo (O.valido);\n"
              "  c) mede o tempo de conversão (mediana de várias repetições);\n"
              "  d) descreve a estrutura da árvore (nós, ×, ⋈, σ, altura).\n"
              "Depois, para provar que a conversão preserva o significado, EXECUTA a árvore da forma\n"
              "JOIN e a da forma vírgulas em bancos aleatórios e confere que dão o mesmo resultado:\n"
              "são duas traduções independentes do mesmo pedido.")
    itens = [(c["id"], f, sql(c, f)) for c in CONSULTAS for f in FORMAS]
    itens += [(f"C{k}", f, sql(consulta_cadeia(k), f)) for k in range(2, 13) for f in FORMAS]
    itens += [(f"E{i + 1}", "extra", q) for i, q in enumerate(EXTRAS_REGRAS)]
    res, tab = [], []
    reg.passo(f"convertendo {len(itens)} consultas ({ctx.cfg.repeticoes_tempo} repetições cada para medir o tempo)")
    for ident, forma, q in itens:
        lin = {"id": ident, "forma": forma, "sql": q}
        try:
            tempos = []
            for _ in range(ctx.cfg.repeticoes_tempo):
                t = time.perf_counter()
                raiz = S.sql_to_ra_tree(q)
                tempos.append(time.perf_counter() - t)
            O._marca_folhas(raiz)
            motivo = None
            try:
                O._valida(raiz, cat)
            except Exception as e:                       # _Invalida ou ErroOtimizador
                motivo = str(e)
            r, _ = decompor(S, O, raiz, cat) if motivo is None else ({}, None)
            lin.update({"convertida": True, "valida_no_catalogo": motivo is None, "motivo_invalida": motivo,
                        "tempo_ms_mediana": 1000 * st.median(tempos), "expressao": raiz.render(),
                        "latex": raiz.render("latex"), "arvore": raiz.tree(), "estrutura": r})
            tab.append([ident, forma, r.get("nos", "—"), r.get("produtos_cartesianos", "—"), r.get("juncoes", "—"),
                        r.get("selecoes", "—"), r.get("altura", "—"), "sim" if motivo is None else "NÃO",
                        num(1000 * st.median(tempos), 2)])
            reg.detalhe(f"{ident} ({forma}): {q}")
            reg.detalhe(f"   → {raiz.render()}")
            if motivo:
                reg.aviso(f"{ident} ({forma}): árvore com referência inválida no catálogo: {motivo}")
        except Exception as e:
            lin.update({"convertida": False, "erro": f"{type(e).__name__}: {e}"})
            tab.append([ident, forma, "—", "—", "—", "—", "—", "ERRO", "—"])
            reg.erro(f"{ident} ({forma}): o conversor falhou: {type(e).__name__}: {e}")
        res.append(lin)
    reg.tabela(["consulta", "forma", "nós", "×", "⋈", "σ", "altura", "válida", "tempo (ms)"], tab,
               "Árvores produzidas pelo conversor")
    ok = sum(1 for x in res if x.get("convertida"))
    val = sum(1 for x in res if x.get("valida_no_catalogo"))
    reg.resultado(f"{ok} de {len(res)} consultas convertidas; {val} com todas as referências válidas no catálogo")

    # Exemplo completo de uma consulta, para o texto do TCC
    ex = next(x for x in res if x["id"] == "Q1" and x["forma"] == "join")
    ex2 = next(x for x in res if x["id"] == "Q1" and x["forma"] == "virgulas")
    reg.subsecao("Exemplo (Q1): o mesmo pedido escrito de duas formas")
    for x in (ex, ex2):
        reg.resultado(f"forma {x['forma']}: {x['sql']}")
        reg.resultado(f"álgebra: {x['expressao']}")
        for l in x["arvore"].splitlines():
            reg.detalhe("   " + l)

    # Equivalência JOIN × vírgulas por execução
    reg.subsecao("Equivalência das duas traduções (JOIN × vírgulas), por execução")
    reg.passo(f"para cada consulta com até 6 tabelas: {ctx.cfg.testes_verif_gp} bancos aleatórios dirigidos "
              f"pela consulta; a árvore JOIN e a árvore vírgulas são executadas e os resultados comparados "
              f"como multiconjuntos")
    eq, tab = [], []
    pares = [(c["id"], sql(c, "join"), sql(c, "virgulas")) for c in CONSULTAS]
    pares += [(f"C{k}", sql(consulta_cadeia(k), "join"), sql(consulta_cadeia(k), "virgulas")) for k in range(2, 7)]
    for ident, qj, qv in pares:
        a, b = ctx.sis.arvore(qj), ctx.sis.arvore(qv)
        est = {}
        t = time.perf_counter()
        ok_, contra = O.verificar_equivalencia(a, b, cat, ctx.cfg.testes_verif_gp, semente=7, estatisticas=est)
        eq.append({"id": ident, "equivalentes": ok_, "bancos": est.get("testes"), "nao_vazios": est.get("nao_vazios"),
                   "tempo_s": time.perf_counter() - t,
                   "contraexemplo": {k: v for k, v in contra.items() if v} if contra else None})
        tab.append([ident, "sim" if ok_ else "NÃO", est.get("testes"), est.get("nao_vazios"),
                    pct(est.get("nao_vazios", 0) / max(est.get("testes", 1), 1), 0)])
        (reg.ok if ok_ else reg.erro)(f"{ident}: {'mesmo resultado' if ok_ else 'RESULTADOS DIFERENTES'} em "
                                      f"{est.get('testes')} bancos ({est.get('nao_vazios')} com resultado não vazio)")
    reg.tabela(["consulta", "equivalentes", "bancos", "com resultado", "% não vazios"], tab,
               "JOIN × vírgulas executadas nos mesmos bancos")
    ctx.arq.salvar("conversor.json", {"consultas": res, "equivalencia_join_virgulas": eq})


# ════════════════════════════════════════════════════════════════════════════════════
# 2. Regras de equivalência como operadores genéticos
# ════════════════════════════════════════════════════════════════════════════════════

def etapa_regras(ctx):
    from consultas import CONSULTAS, EXTRAS_REGRAS, FORMAS, consulta_cadeia, sql
    reg, S, O, cat = ctx.reg, ctx.S, ctx.O, ctx.cat
    reg.secao("regras", "(2) protótipo de PG com DEAP cujos operadores de mutação e cruzamento são regras "
                        "de equivalência da álgebra relacional",
              "a) lista as regras implementadas (funções de O.REGRAS) e a aptidão registrada no DEAP;\n"
              "b) mostra, na expressão inicial de uma consulta, quantas reescritas cada regra oferece\n"
              "   (é desse conjunto que a MUTAÇÃO sorteia);\n"
              "c) roda O.testar_regras: um passeio aleatório pelas regras em cada consulta; CADA passo,\n"
              "   cada 10º conjunto de todas as reescritas possíveis e cada CRUZAMENTO entre árvores\n"
              "   visitadas são executados em bancos aleatórios contra a consulta original.\n"
              "   Uma regra errada aparece como '✗ FALHA'.")
    # a) regras e aptidão
    reg.subsecao("Regras implementadas")
    regras = []
    for f in O.REGRAS:
        doc = " ".join((f.__doc__ or "").split())
        regras.append({"funcao": f.__name__, "descricao": doc})
        reg.resultado(f"{f.__name__}: {doc or '(sem docstring)'}")
    fit = getattr(getattr(O, "creator", None), "FitnessRA", None)
    pesos = getattr(fit, "weights", None)
    reg.resultado(f"aptidão no DEAP: FitnessRA com pesos {pesos} → (custo estimado, nº de nós), ambos minimizados, "
                  f"em ordem lexicográfica (o nº de nós só desempata custos iguais)")

    # b) reescritas disponíveis na expressão inicial
    reg.subsecao("Reescritas disponíveis na expressão inicial (o que a mutação pode sortear)")
    disp = {}
    for ident, forma in (("Q3", "join"), ("Q3", "virgulas")):
        c = next(x for x in CONSULTAS if x["id"] == ident)
        raiz = ctx.sis.arvore(sql(c, forma))
        cont = Counter()
        for nome, cam, novo in O.candidatos(raiz, cat):
            if O.valido(O.substituir(raiz, cam, novo), cat):
                cont[nome] += 1
        disp[f"{ident}_{forma}"] = dict(cont)
        reg.resultado(f"{ident} ({forma}): {sum(cont.values())} reescritas válidas em {len(cont)} regras")
        for nome, q in cont.most_common():
            reg.detalhe(f"{q:4d}  {nome}")

    # c) teste das regras por execução
    consultas = [sql(c, f) for c in CONSULTAS for f in FORMAS] + EXTRAS_REGRAS + \
                [sql(consulta_cadeia(k), "virgulas") for k in (3, 5)]
    reg.subsecao("Teste das regras por execução (O.testar_regras)")
    reg.passo(f"{len(consultas)} consultas; {ctx.cfg.passos_regras} passos de passeio por consulta; "
              f"12 bancos aleatórios por reescrita verificada")
    buf = io.StringIO()
    t = time.perf_counter()
    ok = O.testar_regras(consultas=consultas, cat=cat, passos=ctx.cfg.passos_regras, testes=12,
                         saida=lambda s: buf.write(s + "\n"))
    dt_ = time.perf_counter() - t
    texto = buf.getvalue()
    uso, dentro = {}, False
    for l in texto.splitlines():
        if l.startswith("Regras exercitadas"):
            dentro = True
            continue
        m = re.match(r"^\s+(\d+)\s+(.+)$", l)
        if dentro and m:
            uso[m.group(2)] = int(m.group(1))
    m = re.search(r"Bancos com resultado não vazio: (\d+) de (\d+)", texto)
    bancos = {"nao_vazios": int(m.group(1)), "testes": int(m.group(2))} if m else None
    falhas = texto.count("✗ FALHA")
    for l in texto.splitlines():
        if "FALHA" in l or l.startswith("  SQL") or l.startswith("  antes") or l.startswith("  depois"):
            reg.erro(l.strip())
        elif l.startswith("(ignorada"):
            reg.aviso(l)
    reg.tabela(["regra (ou cruzamento)", "reescritas verificadas"],
               [[n, num(q)] for n, q in sorted(uso.items(), key=lambda x: -x[1])],
               "Uso de cada regra no teste por execução")
    (reg.ok if ok else reg.erro)(f"{'nenhuma falha' if ok else f'{falhas} FALHA(S)'}: {num(sum(uso.values()))} "
                                 f"reescritas verificadas em {num(dt_, 0)} s")
    if bancos:
        reg.resultado(f"{num(bancos['testes'])} bancos aleatórios usados; {pct(bancos['nao_vazios'] / bancos['testes'], 0)} "
                      f"deram resultado não vazio (nos vazios a comparação testa pouco, por isso o gerador é dirigido)")
    ctx.arq.salvar("regras.json", {"ok": ok, "falhas": falhas, "tempo_s": dt_, "regras": regras,
                                   "pesos_aptidao": pesos, "reescritas_disponiveis_inicio": disp,
                                   "uso_por_regra": uso, "total_reescritas": sum(uso.values()),
                                   "bancos_verificacao": bancos, "consultas": consultas, "saida": texto})


# ════════════════════════════════════════════════════════════════════════════════════
# 3. Modelo de custo (função de aptidão)
# ════════════════════════════════════════════════════════════════════════════════════

def _filtros_por_tabela(c):
    out = []
    for t, a in c["tabelas"]:
        fs = [f for f in c["filtros"] if set(re.findall(r"\b([a-z]+)\.", f)) == {a}]
        if fs:
            out.append((t, a, fs))
    return out


def etapa_custo(ctx):
    from consultas import CONSULTAS, sql
    reg, S, O, cat, arq = ctx.reg, ctx.S, ctx.O, ctx.cat, ctx.arq
    reg.secao("custo", "(3) função de aptidão baseada em um modelo de custo que usa estatísticas do "
                       "catálogo (nº de tuplas e de valores distintos por atributo)",
              "a) para cada consulta, abre a expressão original nó a nó com as fórmulas do modelo:\n"
              "   |σA=v(r)| = n_r/V(A,r);  |r ⋈A=B s| = n_r·n_s/max(V(A,r),V(B,s));  b = n·atrib·bytes/bloco;\n"
              "   ⋈ com igualdade = hash join 2(b_r+b_s); × = laço aninhado b_r·b_s+b_r; σ e π em pipeline;\n"
              "   todo resultado de operador binário é materializado.\n"
              "b) confere essas ESTIMATIVAS com CONTAGENS REAIS no PostgreSQL: o resultado de cada\n"
              "   consulta, cada filtro sobre uma tabela e cada junção de duas tabelas. Mede o q-erro =\n"
              "   max(est/real, real/est). Mostra onde as suposições de uniformidade e independência\n"
              "   do modelo acertam e onde erram (o custo depende delas).")
    res = arq.carregar("custo.json", {"consultas": [], "exemplo": None})
    feitas = {x["id"] for x in res["consultas"]}

    # a) exemplo trabalhado (Q1, nas duas formas)
    if res["exemplo"] is None:
        reg.subsecao("Exemplo trabalhado: Q1 nó a nó")
        exemplo = {}
        c = next(x for x in CONSULTAS if x["id"] == "Q1")
        for forma in ("join", "virgulas"):
            raiz = ctx.sis.arvore(sql(c, forma))
            r, nos = decompor(S, O, raiz, cat)
            exemplo[forma] = {"resumo": r, "operadores": nos, "expressao": raiz.render()}
            reg.tabela(["operador (raiz no topo)", "tuplas", "blocos", "custo do nó"], tabela_operadores(nos),
                       f"Q1 forma {forma}: custo total {num(r['custo'])} acessos a bloco")
            for x in nos:
                reg.detalhe(f"{x['operador'][:60]}: {x['formula']}")
        res["exemplo"] = exemplo
        arq.salvar("custo.json", res)

    # b) estatísticas usadas e estimativas × contagens reais
    tem_banco = ctx.db is not None
    if not tem_banco:
        reg.aviso("sem banco: só a parte (a) foi feita; as contagens reais precisam do PostgreSQL")
    reg.subsecao("Estimativas do modelo × contagens reais no PostgreSQL")
    for c in CONSULTAS:
        if c["id"] in feitas or not tem_banco:
            continue
        q = sql(c, "join")
        raiz = ctx.sis.arvore(q)
        r_orig, _ = decompor(S, O, raiz, cat)
        lin = {"id": c["id"], "sql": q, "resumo_original": r_orig, "estatisticas_usadas": {}}
        for t, a in c["tabelas"]:
            _, n, cols = cat.tabela(t)
            citadas = sorted({m.split(".")[1] for f in c["juncoes"] + c["filtros"]
                              for m in re.findall(rf"\b{a}\.\w+", f)})
            lin["estatisticas_usadas"][t] = {"n_r": n, "V": {col: cols.get(col) for col in citadas}}
            reg.detalhe(f"{c['id']}: {t}: n_r = {num(n)}; " + ", ".join(f"V({col}) = {num(cols.get(col))}" for col in citadas))
        reg.passo(f"{c['id']}: contando o resultado real da consulta (SELECT count(*) FROM (<consulta>))")
        est_res = O.estimar(raiz, cat).n
        try:
            t0 = time.perf_counter()
            real = int(ctx.db.valor(f"SELECT count(*) FROM ({q}) AS x"))
            lin["resultado"] = {"estimado": est_res, "real": real, "q_erro": q_erro(est_res, real),
                                "tempo_contagem_s": time.perf_counter() - t0}
            reg.resultado(f"resultado: estimado {num(est_res)} × real {num(real)} tuplas → q-erro {num(q_erro(est_res, real), 2)}")
        except Exception as e:
            lin["resultado"] = {"estimado": est_res, "real": None, "erro": str(e).splitlines()[0]}
            reg.aviso(f"contagem do resultado falhou: {str(e).splitlines()[0]}")
            ctx.db.reconectar()
        lin["filtros"] = []
        for t, a, fs in _filtros_por_tabela(c):
            qf = f"SELECT * FROM {t} {a} WHERE " + " AND ".join(fs)
            est = O.estimar(ctx.sis.arvore(qf), cat).n
            real = int(ctx.db.valor(f"SELECT count(*) FROM {t} {a} WHERE " + " AND ".join(fs)))
            lin["filtros"].append({"tabela": t, "filtro": " AND ".join(fs), "estimado": est, "real": real,
                                   "q_erro": q_erro(est, real)})
            reg.resultado(f"filtro {t}: {' AND '.join(fs)}: estimado {num(est)} × real {num(real)} → "
                          f"q-erro {num(q_erro(est, real), 2)}")
        lin["juncoes"] = []
        aliases = dict((a, t) for t, a in c["tabelas"])
        for j in c["juncoes"]:
            als = sorted(set(re.findall(r"\b([a-z]+)\.", j)))
            if len(als) != 2:
                continue
            t1, t2 = aliases[als[0]], aliases[als[1]]
            qj = f"SELECT * FROM {t1} {als[0]} JOIN {t2} {als[1]} ON {j}"
            est = O.estimar(ctx.sis.arvore(qj), cat).n
            try:
                real = int(ctx.db.valor(f"SELECT count(*) FROM {t1} {als[0]} JOIN {t2} {als[1]} ON {j}"))
            except Exception as e:
                reg.aviso(f"contagem da junção {j} falhou: {str(e).splitlines()[0]}")
                ctx.db.reconectar()
                continue
            lin["juncoes"].append({"juncao": j, "tabelas": [t1, t2], "estimado": est, "real": real,
                                   "q_erro": q_erro(est, real)})
            reg.resultado(f"junção {t1} ⋈ {t2} ({j}): estimado {num(est)} × real {num(real)} → "
                          f"q-erro {num(q_erro(est, real), 2)}")
        res["consultas"].append(lin)
        arq.salvar("custo.json", res)

    # resumo
    if res["consultas"]:
        def qs(chave):
            return [x["q_erro"] for c in res["consultas"] for x in c.get(chave, []) if x.get("q_erro")]
        qres = [c["resultado"]["q_erro"] for c in res["consultas"] if c.get("resultado", {}).get("q_erro")]
        linhas = []
        for nome, xs in (("filtros sobre uma tabela", qs("filtros")), ("junções de duas tabelas", qs("juncoes")),
                         ("resultado da consulta inteira", qres)):
            r = resumo(xs)
            if r["n"]:
                linhas.append([nome, r["n"], num(r["mediana"], 2), num(r["q3"], 2), num(r["max"], 2),
                               pct(sum(1 for x in xs if x <= 2) / len(xs), 0)])
        reg.tabela(["o que foi estimado", "casos", "q-erro mediano", "3º quartil", "máximo", "q-erro ≤ 2"], linhas,
                   "Qualidade das estimativas de cardinalidade (1 = exata)")
        res["resumo_q_erro"] = {"filtros": resumo(qs("filtros")), "juncoes": resumo(qs("juncoes")),
                                "resultado": resumo(qres)}
        arq.salvar("custo.json", res)


# ════════════════════════════════════════════════════════════════════════════════════
# 5. Comparação: original × PG × heurística (e bases adicionais)
# ════════════════════════════════════════════════════════════════════════════════════

def _rodar_gp(ctx, q, semente, verificar=True, testes=None, **kw):
    """Uma execução da PG, com tempo, convergência e verificação. Devolve (dict, Resultado)."""
    O = ctx.O
    params = dict(ctx.cfg.ga_kw)
    params.update(kw)
    t = time.perf_counter()
    r = O.otimizar(q, ctx.cat, semente=semente, verificar=verificar,
                   testes_verificacao=testes or ctx.cfg.testes_verif_gp, **params)
    dt_ = time.perf_counter() - t
    conv = convergencia(r.logbook)
    hist = Counter(r.historico)
    cruz = sum(q for n, q in hist.items() if n.startswith("cruzamento"))
    d = {"semente": semente, "parametros": params, "tempo_s": dt_, "custo_orig": r.custo_original,
         "custo_otim": r.custo_otimizado, "verificada": r.verificada, "testes_verificacao": r.testes if verificar else 0,
         "bancos_nao_vazios": r.bancos_nao_vazios, "regras_na_linhagem": dict(hist),
         "mutacoes_na_linhagem": sum(hist.values()) - cruz, "cruzamentos_na_linhagem": cruz,
         "expr_otim": r.otimizada.render(), **conv}
    return d, r


def _linha_gp(d, ger):
    v = d["verificada"]
    vtxt = ("verificação: " + (f"{d['testes_verificacao']} bancos, {d['bancos_nao_vazios']} com resultado, "
                               "0 divergências" if v is True else "DIVERGIU!" if v is False else f"não feita ({v})"))
    return (f"semente {d['semente']:2d}: custo {num(d['custo_orig'])} → {num(d['custo_otim'])} "
            f"({txt_razao(d['custo_orig'], d['custo_otim'])}); melhor na geração {d['geracao_do_melhor']} de {ger} "
            f"({num(d['avaliacoes_ate_melhor'])} de {num(d['avaliacoes_total'])} avaliações); {num(d['tempo_s'], 1)} s; {vtxt}")


def etapa_comparacao(ctx):
    reg, S, O, cat, arq, cfg = ctx.reg, ctx.S, ctx.O, ctx.cat, ctx.arq, ctx.cfg
    ger, pop = _geracoes(ctx)
    reg.secao("comparacao", "(5) comparar o custo estimado da expressão gerada direto do SQL com o da "
                            "encontrada pela PG, nas formas JOIN e vírgulas, e comparar a PG com a otimização "
                            "heurística clássica",
              f"Para cada consulta Q1–Q8 em cada forma:\n"
              f"  • ORIGINAL: a tradução direta do SQL (ponto de partida de todos os métodos);\n"
              f"  • PG: {len(cfg.sementes_gp)} execuções independentes (sementes {cfg.sementes_gp[0]}–{cfg.sementes_gp[-1]}), "
              f"população {pop}, {ger} gerações;\n"
              f"    cada resultado é verificado em {cfg.testes_verif_gp} bancos aleatórios;\n"
              f"  • HEURÍSTICA clássica: determinística (passos dos livros-texto);\n"
              f"  • PROGRAMAÇÃO DINÂMICA (System R, bushy) + subida de encosta: referência de ótimo;\n"
              f"  • SUBIDA DE ENCOSTA e BUSCA ALEATÓRIA com o mesmo nº de avaliações da PG: mostram\n"
              f"    quanto do ganho vem da busca evolutiva e quanto das próprias regras.\n"
              f"'Melhor conhecido' = menor custo achado por QUALQUER método nas DUAS formas da consulta\n"
              f"(as duas pedem o mesmo resultado, então o melhor plano de uma vale para a outra).\n"
              f"Os testes estatísticos (Wilcoxon pareado, exato) usam a mediana das sementes da PG.")
    dados = arq.carregar("comparacao.json", {"itens": []})
    feitos = {(x["id"], x["forma"]) for x in dados["itens"]}
    todos = _consultas_ref()
    for k, (c, forma, q) in enumerate(todos, 1):
        if (c["id"], forma) in feitos:
            continue
        reg.subsecao(f"[{k}/{len(todos)}] {c['id']} ({forma}) — {c['descricao']}")
        reg.detalhe(f"SQL: {q}")
        orig = ctx.sis.arvore(q)
        r_orig, nos_orig = decompor(S, O, orig, cat)
        reg.resultado(f"ORIGINAL: {frase_resumo(r_orig)}")
        reg.detalhe(f"expressão original: {orig.render()}")

        reg.passo(f"PG: {len(cfg.sementes_gp)} execuções")
        execs, r1 = [], None
        for s in cfg.sementes_gp:
            d, r = _rodar_gp(ctx, q, s)
            d["resumo_otim"] = decompor(S, O, r.otimizada, cat)[0]
            execs.append(d)
            reg.resultado(_linha_gp(d, ger))
            reg.detalhe(f"   min por geração: {[round(x) for x in d['min_por_geracao']]}")
            if r1 is None or d["custo_otim"] < r1[0]["custo_otim"]:
                r1 = (d, r)
        melhor_gp = r1[1]
        r_gp, nos_gp = decompor(S, O, melhor_gp.otimizada, cat)
        reg.detalhe(f"melhor expressão da PG (semente {r1[0]['semente']}): {melhor_gp.otimizada.render()}")

        reg.passo("HEURÍSTICA clássica")
        passos = []
        t = time.perf_counter()
        try:
            h = heuristica_classica(S, O, ctx.sis.arvore(q), cat, passos)
            heur = {"custo": O.custo(h, cat), "tempo_s": time.perf_counter() - t, "expr": h.render(),
                    "resumo": decompor(S, O, h, cat)[0], "passos": passos}
            reg.resultado(f"heurística: custo {num(heur['custo'])} ({num(heur['tempo_s'] * 1000, 1)} ms); {frase_resumo(heur['resumo'])}")
            for p in passos:
                reg.detalhe("   " + p)
        except HeuristicaNaoAplica as e:
            heur = {"custo": None, "motivo": str(e)}
            reg.aviso(f"heurística não se aplica: {e}")

        reg.passo("PROGRAMAÇÃO DINÂMICA + subida de encosta (referência de ótimo)")
        pd = programacao_dinamica(S, O, ctx.sis.arvore(q), cat)
        if pd["ok"]:
            reg.resultado(f"programação dinâmica: custo {num(pd['custo_antes_encosta'])}, depois da encosta "
                          f"{num(pd['custo'])}; {num(pd['planos_avaliados'])} planos avaliados em {num(pd['segundos'], 2)} s")
            pd_out = {k: v for k, v in pd.items() if k != "arvore"}
            pd_out["expr"] = pd["arvore"].render()
        else:
            pd_out = {"ok": False, "motivo": pd["motivo"], "custo": None}
            reg.aviso(f"programação dinâmica não se aplica: {pd['motivo']}")

        reg.passo("SUBIDA DE ENCOSTA (sempre a melhor reescrita imediata)")
        t = time.perf_counter()
        a_hc, c_hc, p_hc, av_hc = subida_de_encosta(S, O, ctx.sis.arvore(q), cat)
        enc = {"custo": c_hc, "passos": p_hc, "avaliacoes": av_hc, "tempo_s": time.perf_counter() - t, "expr": a_hc.render()}
        reg.resultado(f"subida de encosta: custo {num(c_hc)} após {p_hc} passos ({num(av_hc)} avaliações, "
                      f"{num(enc['tempo_s'], 1)} s) — parou num {'ótimo local' if c_hc > r1[0]['custo_otim'] * 1.0001 else 'ponto tão bom quanto a PG'}")

        reg.passo(f"BUSCA ALEATÓRIA ({cfg.sementes_aleatoria} sementes, cada uma com o nº de avaliações da PG de mesma semente)")
        aleat = []
        for d in execs[:cfg.sementes_aleatoria]:
            t = time.perf_counter()
            _, c_ra = busca_aleatoria(S, O, ctx.sis.arvore(q), cat, d["avaliacoes_total"], semente=d["semente"])
            aleat.append({"semente": d["semente"], "avaliacoes": d["avaliacoes_total"], "custo": c_ra,
                          "tempo_s": time.perf_counter() - t})
            reg.resultado(f"busca aleatória semente {d['semente']}: custo {num(c_ra)} com {num(d['avaliacoes_total'])} avaliações")

        custos_gp = [d["custo_otim"] for d in execs]
        item = {"id": c["id"], "forma": forma, "descricao": c["descricao"], "sql": q,
                "expr_orig": orig.render(), "arvore_orig": orig.tree(), "resumo_orig": r_orig, "operadores_orig": nos_orig,
                "gp": execs, "gp_resumo": resumo(custos_gp),
                "gp_melhor": {"semente": r1[0]["semente"], "expr": melhor_gp.otimizada.render(),
                              "arvore": melhor_gp.otimizada.tree(), "resumo": r_gp, "operadores": nos_gp,
                              "relatorio": melhor_gp.relatorio()},
                "heuristica": heur, "programacao_dinamica": pd_out, "subida_encosta": enc, "busca_aleatoria": aleat}
        dados["itens"].append(item)
        arq.salvar("comparacao.json", dados)
        m = st.median(custos_gp)
        c_al = st.median(a["custo"] for a in aleat)
        ch = heur.get("custo")

        def lin_(nome, v):
            return [nome, num(v), txt_razao(r_orig["custo"], v), "—" if (v is None or not ch) else num(v / ch, 3)]
        reg.tabela(["método", "custo estimado", "vezes mais barato que o original", "custo ÷ custo da heurística"],
                   [lin_("original (tradução do SQL)", r_orig["custo"]), lin_(f"PG (mediana de {len(custos_gp)} sementes)", m),
                    lin_("PG (melhor semente)", min(custos_gp)), lin_("PG (pior semente)", max(custos_gp)),
                    lin_("heurística clássica", ch), lin_("prog. dinâmica + encosta", pd_out.get("custo")),
                    lin_("subida de encosta", c_hc), lin_("busca aleatória (mediana)", c_al)],
                   f"{c['id']} ({forma}) — na última coluna, < 1 = melhor que a heurística, 1,000 = igual")

    _analise_comparacao(ctx, dados)


def _analise_comparacao(ctx, dados):
    """Melhor conhecido por consulta, distâncias e testes estatísticos."""
    reg, arq = ctx.reg, ctx.arq
    itens = dados["itens"]
    if not itens:
        return
    reg.subsecao("Análise conjunta das consultas")
    ids = sorted({x["id"] for x in itens}, key=lambda s: int(s[1:]))
    melhor = {}
    for i in ids:
        cand = []
        for x in itens:
            if x["id"] != i:
                continue
            cand += [d["custo_otim"] for d in x["gp"]]
            cand += [v for v in (x["heuristica"].get("custo"), x["programacao_dinamica"].get("custo"),
                                 x["subida_encosta"]["custo"]) if v is not None]
            cand += [a["custo"] for a in x["busca_aleatoria"]]
        melhor[i] = min(cand)
    reg.passo("'melhor conhecido' de cada consulta = menor custo achado por qualquer método, nas duas formas")
    tab, por_item = [], []
    for x in itens:
        b = melhor[x["id"]]
        m = x["gp_resumo"]["mediana"]
        sucesso = sum(1 for d in x["gp"] if d["custo_otim"] <= b * 1.001) / len(x["gp"])
        h = x["heuristica"].get("custo")
        pi = {"id": x["id"], "forma": x["forma"], "original": x["resumo_orig"]["custo"], "gp_mediana": m,
              "gp_min": x["gp_resumo"]["min"], "gp_max": x["gp_resumo"]["max"], "heuristica": h,
              "pd": x["programacao_dinamica"].get("custo"), "encosta": x["subida_encosta"]["custo"],
              "aleatoria": st.median(a["custo"] for a in x["busca_aleatoria"]), "melhor_conhecido": b,
              "gp_razao_melhor": m / b, "gp_taxa_sucesso": sucesso,
              "gp_tempo_mediano_s": st.median(d["tempo_s"] for d in x["gp"])}
        por_item.append(pi)
        tab.append([x["id"], x["forma"], num(pi["original"]), num(m), num(h), num(pi["pd"]), num(b),
                    txt_razao(pi["original"], m), num(m / b, 3), pct(sucesso, 0)])
    reg.tabela(["cons.", "forma", "original", "PG mediana", "heurística", "PD+encosta", "melhor conhecido",
                "orig÷PG", "PG/melhor", "PG atingiu o melhor"], tab,
               "Resumo (PG/melhor = 1,000 → a mediana da PG já é o melhor plano conhecido)")

    def teste(nome_a, nome_b, a, b, descr):
        r = wilcoxon(a, b, nome_a=nome_a, nome_b=nome_b)
        r["descricao"] = descr
        r["metodos"] = [nome_a, nome_b]
        reg.resultado(f"{nome_a} × {nome_b}: {r['n_pares']} pares; {nome_a} melhor em {r['a_melhor']}, "
                      f"empates {r['empates']}, {nome_b} melhor em {r['b_melhor']}; {r['conclusao']}")
        return r

    reg.passo("testes de Wilcoxon pareados (bilaterais, p exato), sobre log(custo); cada par = uma consulta numa forma:")
    P = por_item
    testes = {
        "pg_x_original": teste("PG", "original", [p["gp_mediana"] for p in P], [p["original"] for p in P],
                               "mediana da PG contra a expressão original"),
        "pg_x_heuristica": teste("PG", "heurística", [p["gp_mediana"] for p in P], [p["heuristica"] for p in P],
                                 "mediana da PG contra a heurística clássica"),
        "pg_x_encosta": teste("PG", "subida de encosta", [p["gp_mediana"] for p in P], [p["encosta"] for p in P],
                              "mediana da PG contra a subida de encosta"),
        "pg_x_aleatoria": teste("PG", "busca aleatória", [p["gp_mediana"] for p in P], [p["aleatoria"] for p in P],
                                "mediana da PG contra a mediana da busca aleatória (mesmo orçamento)"),
    }
    js = {p["id"]: p for p in P if p["forma"] == "join"}
    vs = {p["id"]: p for p in P if p["forma"] == "virgulas"}
    comuns = [i for i in ids if i in js and i in vs]
    testes["pg_join_x_pg_virgulas"] = teste(
        "PG a partir de JOIN", "PG a partir de vírgulas", [js[i]["gp_mediana"] for i in comuns],
        [vs[i]["gp_mediana"] for i in comuns],
        "a PG chega ao mesmo custo partindo das duas traduções? (p alto = sim)")
    testes["original_join_x_virgulas"] = teste(
        "original JOIN", "original vírgulas", [js[i]["original"] for i in comuns], [vs[i]["original"] for i in comuns],
        "quanto a escrita do SQL muda a expressão inicial")
    gm = {"orig_sobre_pg": media_geometrica([p["original"] / p["gp_mediana"] for p in P]),
          "heur_sobre_pg": media_geometrica([p["heuristica"] / p["gp_mediana"] for p in P if p["heuristica"]]),
          "pg_sobre_melhor": media_geometrica([p["gp_razao_melhor"] for p in P])}
    reg.resultado(f"média geométrica das razões: original/PG = {num(gm['orig_sobre_pg'], 1)}×; "
                  f"heurística/PG = {num(gm['heur_sobre_pg'], 3)}; PG/melhor conhecido = {num(gm['pg_sobre_melhor'], 3)}")
    verif = [d["verificada"] for x in itens for d in x["gp"]]
    reg.resultado(f"verificação das {len(verif)} execuções da PG: {sum(v is True for v in verif)} confirmadas, "
                  f"{sum(v is False for v in verif)} divergentes, {sum(v not in (True, False) for v in verif)} não verificadas")
    dados["analise"] = {"melhor_conhecido": melhor, "por_item": por_item, "testes": testes, "medias_geometricas": gm}
    arq.salvar("comparacao.json", dados)


# ════════════════════════════════════════════════════════════════════════════════════
# 4. Verificação por execução
# ════════════════════════════════════════════════════════════════════════════════════

_TROCA_OP = {"=": "<>", "<>": "=", ">": "<=", "<": ">=", ">=": "<", "<=": ">"}
_FRONTEIRA = {">": ">=", ">=": ">", "<": "<=", "<=": "<"}


def _limpa_caches(O, raiz):
    for _, n in O.nos(raiz):
        for k in ("_esq", "_est", "_sig", "_perfil"):
            n.__dict__.pop(k, None)


def _mutantes(ctx, raiz):
    """Gera expressões ERRADAS de propósito, a partir da expressão original, para medir se a
    verificação por execução as detecta (teste de mutação). Tipos:
      remove_filtro     tira uma condição de filtro (coluna comparada com constante)
      inverte_filtro    troca o operador por seu complemento (= ↔ ≠, > ↔ ≤, ...)
      fronteira         troca > por ≥ (ou < por ≤): muda só o valor da fronteira
      troca_constante   troca a constante do filtro por outra
      remove_juncao     tira uma condição de junção (coluna = coluna)
    Junções internas trocadas por externas não entram: com filtro acima delas o resultado
    costuma ser o mesmo (o mutante seria equivalente de verdade, e não um erro)."""
    S, O = ctx.S, ctx.O
    out = []

    def conds_de(n):
        if isinstance(n, S.Selection):
            return O.conjuncoes(n.condition)
        if isinstance(n, S.Join) and n.condition is not None:
            return O.conjuncoes(n.condition)
        return []

    def eh_filtro(c):
        return (isinstance(c, S.BinOp) and c.op in _TROCA_OP and
                ((isinstance(c.left, S.Column) and isinstance(c.right, S.Literal)) or
                 (isinstance(c.right, S.Column) and isinstance(c.left, S.Literal))))

    def eh_juncao(c):
        return isinstance(c, S.BinOp) and c.op == "=" and isinstance(c.left, S.Column) and isinstance(c.right, S.Column)

    locais = []
    for cam, n in O.nos(raiz):
        for j, c in enumerate(conds_de(n)):
            locais.append((cam, j, c))

    def monta(cam, j, nova_cond, tipo, descr):
        m = copy.deepcopy(raiz)
        _limpa_caches(O, m)
        alvo = m
        for a in cam:
            alvo = getattr(alvo, a)
        cs = conds_de(alvo)
        cs = cs[:j] + ([nova_cond] if nova_cond is not None else []) + cs[j + 1:]
        if isinstance(alvo, S.Selection):
            novo = S.Selection(O.e_logico(cs), alvo.child) if cs else alvo.child
        else:
            novo = (S.Join(alvo.kind, O.e_logico(cs), alvo.using, alvo.left, alvo.right) if cs
                    else S.Product(alvo.left, alvo.right))
        m = O.substituir(m, cam, novo)
        _limpa_caches(O, m)
        O._marca_folhas(m)
        if O.valido(m, ctx.cat) and m.render() != raiz.render():
            out.append({"tipo": tipo, "descricao": descr, "arvore": m})

    for cam, j, c in locais:
        f = S.fmt(c)
        if eh_filtro(c):
            monta(cam, j, None, "remove_filtro", f"remove {f}")
            monta(cam, j, S.BinOp(_TROCA_OP[c.op], c.left, c.right), "inverte_filtro",
                  f"{f} → {S.fmt(S.BinOp(_TROCA_OP[c.op], c.left, c.right))}")
            if c.op in _FRONTEIRA:
                monta(cam, j, S.BinOp(_FRONTEIRA[c.op], c.left, c.right), "fronteira",
                      f"{f} → {S.fmt(S.BinOp(_FRONTEIRA[c.op], c.left, c.right))}")
            lit = c.right if isinstance(c.right, S.Literal) else c.left
            v = lit.value
            if v.startswith("'"):
                novo_v = "'valor_que_nao_existe'"
            elif v in ("TRUE", "FALSE"):
                novo_v = "FALSE" if v == "TRUE" else "TRUE"
            else:
                novo_v = str(O._valor_literal(v) + 1)
            nl = S.Literal(novo_v)
            nc = S.BinOp(c.op, c.left, nl) if lit is c.right else S.BinOp(c.op, nl, c.right)
            monta(cam, j, nc, "troca_constante", f"{f} → {S.fmt(nc)}")
        elif eh_juncao(c):
            monta(cam, j, None, "remove_juncao", f"remove {f}")
    return out


def etapa_verificacao(ctx):
    from consultas import CONSULTAS, sql
    reg, S, O, cat, arq, cfg = ctx.reg, ctx.S, ctx.O, ctx.cat, ctx.arq, ctx.cfg
    reg.secao("verificacao", "(4) verificar, por execução em bancos de dados gerados aleatoriamente, que as "
                             "expressões otimizadas retornam o mesmo resultado que as originais",
              "a) RESUMO das verificações já feitas dentro de cada execução da PG (etapa comparacao);\n"
              f"b) REVERIFICAÇÃO independente: a melhor expressão da PG, a da heurística e a da prog.\n"
              f"   dinâmica de cada consulta são executadas contra a original em {cfg.testes_verif_extra} NOVOS\n"
              "   bancos (outra semente), com o gerador dirigido pela consulta;\n"
              "c) PODER DE DETECÇÃO (teste de mutação): cria expressões ERRADAS de propósito (tira um\n"
              "   filtro, inverte uma comparação, muda uma constante, tira uma condição de junção...) e\n"
              "   mede quantas a verificação acusa. Faz isso com o gerador dirigido (o usado no\n"
              "   otimizador) e com o gerador ingênuo (valores independentes), para mostrar por que o\n"
              "   gerador dirigido é necessário. Uma verificação que nunca falha só prova algo se ela\n"
              "   for capaz de falhar.")
    comp = arq.carregar("comparacao.json")
    res = arq.carregar("verificacao.json", {"reverificacao": [], "mutantes": []})

    # a) resumo
    if comp:
        v = [d for x in comp["itens"] for d in x["gp"]]
        ok = sum(d["verificada"] is True for d in v)
        nv = [d["bancos_nao_vazios"] / d["testes_verificacao"] for d in v if d.get("testes_verificacao")]
        res["dentro_da_pg"] = {"execucoes": len(v), "confirmadas": ok,
                               "divergentes": sum(d["verificada"] is False for d in v),
                               "bancos_por_execucao": v[0]["testes_verificacao"] if v else None,
                               "fracao_nao_vazios": resumo(nv)}
        reg.resultado(f"dentro da PG: {ok} de {len(v)} execuções confirmadas por execução; "
                      f"bancos com resultado não vazio: mediana {pct(st.median(nv) if nv else 0, 0)}")
    else:
        reg.aviso("comparacao.json não existe: rode a etapa 'comparacao' antes para reverificar os seus resultados")

    # b) reverificação independente
    if comp:
        reg.subsecao("Reverificação independente")
        feitos = {(x["id"], x["forma"], x["metodo"]) for x in res["reverificacao"]}
        tab = []
        for x in comp["itens"]:
            orig = ctx.sis.arvore(x["sql"])
            alvos = [("PG", _reconstroi_melhor_gp(ctx, x))]
            try:
                alvos.append(("heurística", heuristica_classica(S, O, ctx.sis.arvore(x["sql"]), cat)))
            except HeuristicaNaoAplica:
                pass
            pd = programacao_dinamica(S, O, ctx.sis.arvore(x["sql"]), cat)
            if pd["ok"]:
                alvos.append(("prog. dinâmica", pd["arvore"]))
            for metodo, arv in alvos:
                if (x["id"], x["forma"], metodo) in feitos or arv is None:
                    continue
                est = {}
                t = time.perf_counter()
                ok_, contra = O.verificar_equivalencia(orig, arv, cat, cfg.testes_verif_extra, semente=20261121,
                                                       estatisticas=est)
                lin = {"id": x["id"], "forma": x["forma"], "metodo": metodo, "ok": ok_, "bancos": est.get("testes"),
                       "nao_vazios": est.get("nao_vazios"), "tempo_s": time.perf_counter() - t, "expr": arv.render()}
                res["reverificacao"].append(lin)
                (reg.ok if ok_ else reg.erro)(f"{x['id']} ({x['forma']}) {metodo}: "
                                              f"{'mesmo resultado' if ok_ else 'DIVERGIU'} em {est.get('testes')} bancos "
                                              f"({est.get('nao_vazios')} não vazios)")
                tab.append([x["id"], x["forma"], metodo, "sim" if ok_ else "NÃO", est.get("testes"), est.get("nao_vazios")])
            arq.salvar("verificacao.json", res)

    # c) mutantes
    reg.subsecao("Poder de detecção: teste de mutação")
    feitos = {(m["id"], m["forma"]) for m in res["mutantes"]}
    for c in CONSULTAS:
        for forma in ("join", "virgulas"):
            if (c["id"], forma) in feitos:
                continue
            raiz = ctx.sis.arvore(sql(c, forma))
            muts = _mutantes(ctx, raiz)
            reg.passo(f"{c['id']} ({forma}): {len(muts)} mutantes gerados; cada um executado em até "
                      f"{cfg.testes_mutantes} bancos com cada gerador")
            lst = []
            for k, m in enumerate(muts):
                r = {"tipo": m["tipo"], "descricao": m["descricao"]}
                for nome, dirigido in (("dirigido", True), ("ingenuo", False)):
                    est = {}
                    ok_, _ = O.verificar_equivalencia(raiz, m["arvore"], cat, cfg.testes_mutantes, semente=100 + k,
                                                      dirigido=dirigido, estatisticas=est)
                    r[nome] = {"detectado": not ok_, "bancos_ate_detectar": est.get("testes") if not ok_ else None,
                               "nao_vazios": est.get("nao_vazios")}
                lst.append(r)
                reg.detalhe(f"{m['tipo']:16s} {m['descricao'][:60]:60s} dirigido: "
                            f"{'detectado no banco ' + str(r['dirigido']['bancos_ate_detectar']) if r['dirigido']['detectado'] else 'NÃO detectado'}; "
                            f"ingênuo: {'detectado no banco ' + str(r['ingenuo']['bancos_ate_detectar']) if r['ingenuo']['detectado'] else 'NÃO detectado'}")
            det_d = sum(r["dirigido"]["detectado"] for r in lst)
            det_i = sum(r["ingenuo"]["detectado"] for r in lst)
            reg.resultado(f"{c['id']} ({forma}): detectados {det_d}/{len(lst)} com o gerador dirigido e "
                          f"{det_i}/{len(lst)} com o ingênuo")
            res["mutantes"].append({"id": c["id"], "forma": forma, "mutantes": lst})
            arq.salvar("verificacao.json", res)

    # resumo por tipo
    por_tipo = {}
    for g in res["mutantes"]:
        for m in g["mutantes"]:
            t = por_tipo.setdefault(m["tipo"], {"total": 0, "dirigido": 0, "ingenuo": 0, "bancos": []})
            t["total"] += 1
            t["dirigido"] += m["dirigido"]["detectado"]
            t["ingenuo"] += m["ingenuo"]["detectado"]
            if m["dirigido"]["detectado"]:
                t["bancos"].append(m["dirigido"]["bancos_ate_detectar"])
    linhas = [[t, v["total"], f"{v['dirigido']} ({pct(v['dirigido'] / v['total'], 0)})",
               f"{v['ingenuo']} ({pct(v['ingenuo'] / v['total'], 0)})",
               num(st.median(v["bancos"])) if v["bancos"] else "—"] for t, v in sorted(por_tipo.items())]
    tot = {k: sum(v[k] for v in por_tipo.values()) for k in ("total", "dirigido", "ingenuo")}
    if tot["total"]:
        linhas.append(["TOTAL", tot["total"], f"{tot['dirigido']} ({pct(tot['dirigido'] / tot['total'], 0)})",
                       f"{tot['ingenuo']} ({pct(tot['ingenuo'] / tot['total'], 0)})", ""])
    reg.tabela(["tipo de erro introduzido", "mutantes", "detectados (dirigido)", "detectados (ingênuo)",
                "bancos até detectar (mediana)"], linhas, "Teste de mutação da verificação por execução")
    if res["reverificacao"]:
        ok = sum(x["ok"] for x in res["reverificacao"])
        reg.resultado(f"reverificação independente: {ok} de {len(res['reverificacao'])} expressões confirmadas")
    res["mutantes_por_tipo"] = por_tipo
    arq.salvar("verificacao.json", res)


def _reconstroi_melhor_gp(ctx, item):
    """Refaz a execução da PG com a semente da melhor expressão (é determinística) para ter
    a árvore de novo; o JSON só guarda o texto. Confere que o texto bate."""
    s = item["gp_melhor"]["semente"]
    params = next(d["parametros"] for d in item["gp"] if d["semente"] == s)
    r = ctx.O.otimizar(item["sql"], ctx.cat, semente=s, verificar=False, **params)
    if r.otimizada.render() != item["gp_melhor"]["expr"]:
        ctx.reg.aviso(f"{item['id']} ({item['forma']}): a PG com semente {s} não reproduziu a mesma expressão; "
                      f"verificando a expressão reproduzida")
    return r.otimizada


# ════════════════════════════════════════════════════════════════════════════════════
# 6. Parâmetros do algoritmo
# ════════════════════════════════════════════════════════════════════════════════════

def etapa_parametros(ctx):
    from consultas import CONSULTAS_PARAMETROS, por_id, sql
    reg, O, cat, arq, cfg = ctx.reg, ctx.O, ctx.cat, ctx.arq, ctx.cfg
    reg.secao("parametros", "(6) avaliar a influência dos parâmetros do algoritmo (população, gerações, taxas de "
                            "cruzamento e mutação) na qualidade final e na velocidade de convergência",
              "Um parâmetro varia por vez; os outros ficam no padrão do otimizador (população 60,\n"
              "120 filhos por geração, 40 gerações, cruzamento 0,3, mutação 0,7). Cada configuração\n"
              f"roda com {len(cfg.sementes_param)} sementes. Medidas por configuração:\n"
              "  QUALIDADE: custo final (mediana e quartis), razão para o melhor conhecido e TAXA DE\n"
              "             SUCESSO (fração das sementes que chegam ao melhor conhecido, ±0,1%);\n"
              "  VELOCIDADE: geração em que o melhor apareceu, geração com 95% da redução final,\n"
              "              avaliações de aptidão até o melhor e tempo.\n"
              "POPULAÇÃO: o nº de filhos por geração acompanha a população (λ = 2μ, a proporção padrão).\n"
              "GERAÇÕES: com a mesma semente, uma execução de G gerações é idêntica às primeiras G\n"
              "gerações de uma execução mais longa; por isso roda-se UMA vez com o maior valor e lê-se a\n"
              "curva em cada G da grade (é exato, não aproximação).\n"
              "Os resultados não são verificados um a um aqui (a etapa verificacao cobre isso); só a\n"
              "melhor expressão de cada configuração é executada em 40 bancos, por segurança.")
    comp = arq.carregar("comparacao.json") or {}
    melhor_ref = (comp.get("analise") or {}).get("melhor_conhecido", {})
    res = arq.carregar("parametros.json", {"consultas": {}})
    for ident, forma in CONSULTAS_PARAMETROS:
        chave = f"{ident}_{forma}"
        q = sql(por_id(ident), forma)
        R = res["consultas"].setdefault(chave, {"sql": q, "grades": {}})
        reg.subsecao(f"{ident} ({forma})")
        orig = ctx.sis.arvore(q)
        R["custo_original"] = O.custo(orig, cat)
        g_pad = _geracoes(ctx)[0]           # 40 na bateria completa (padrão do otimizador)

        def rodar(rotulo, **kw):
            execs, melhor = [], None
            for s in cfg.sementes_param:
                d, r = _rodar_gp(ctx, q, s, verificar=False, **kw)
                for k in ("expr_otim", "regras_na_linhagem"):
                    d.pop(k, None)
                execs.append(d)
                if melhor is None or r.custo_otimizado < melhor.custo_otimizado:
                    melhor = r
            ok_, _ = O.verificar_equivalencia(orig, melhor.otimizada, cat, 40, semente=5)
            return execs, ok_

        # população (λ = 2μ)
        if "populacao" not in R["grades"]:
            lin = []
            for p in cfg.grade_populacao:
                execs, ok_ = rodar(f"pop {p}", populacao=p, filhos_por_geracao=2 * p, geracoes=g_pad)
                lin.append({"valor": p, "execucoes": execs, "melhor_verificado": ok_})
                _log_config(reg, f"população μ={p} (λ={2 * p})", execs, ok_)
            R["grades"]["populacao"] = lin
            arq.salvar("parametros.json", res)
        # gerações (uma execução longa por semente)
        if "geracoes" not in R["grades"]:
            gmax = max(cfg.grade_geracoes)
            reg.passo(f"gerações: {len(cfg.sementes_param)} execuções de {gmax} gerações; a curva é lida em {cfg.grade_geracoes}")
            execs, ok_ = rodar(f"ger {gmax}", geracoes=gmax)
            lin = []
            for gg in cfg.grade_geracoes:
                sub = []
                for d in execs:
                    curva = d["min_por_geracao"][:gg + 1]
                    final = curva[-1]
                    gm = next(i for i, v in enumerate(curva) if v <= final * (1 + 1e-9))
                    red = curva[0] - final
                    g95 = next(i for i, v in enumerate(curva) if v <= (curva[0] - 0.95 * red) * (1 + 1e-9)) if red > 0 else 0
                    aval = d["avaliacoes_por_geracao"][:gg + 1]
                    sub.append({"semente": d["semente"], "custo_otim": final, "geracao_do_melhor": gm, "geracao_95": g95,
                                "avaliacoes_total": sum(aval), "avaliacoes_ate_melhor": sum(aval[:gm + 1]),
                                "tempo_s": d["tempo_s"] * (sum(aval) / max(d["avaliacoes_total"], 1)),
                                "min_por_geracao": curva})
                lin.append({"valor": gg, "execucoes": sub, "melhor_verificado": ok_})
                _log_config(reg, f"{gg} gerações", sub, ok_)
            R["grades"]["geracoes"] = lin
            arq.salvar("parametros.json", res)
        # taxas de cruzamento e mutação
        if "operadores" not in R["grades"]:
            lin = []
            for cx, mu in cfg.grade_operadores:
                execs, ok_ = rodar(f"cx {cx}", prob_cruzamento=cx, prob_mutacao=mu, geracoes=g_pad)
                lin.append({"valor": [cx, mu], "execucoes": execs, "melhor_verificado": ok_})
                _log_config(reg, f"cruzamento {num(cx, 1)} / mutação {num(mu, 1)}", execs, ok_)
            R["grades"]["operadores"] = lin
            arq.salvar("parametros.json", res)

        # melhor conhecido para esta consulta: o da comparação (se houver) ou o menor visto aqui
        vistos = [d["custo_otim"] for g in R["grades"].values() for c_ in g for d in c_["execucoes"]]
        fontes = {"PG nesta etapa": min(vistos)}
        if ident in melhor_ref:
            fontes["etapa comparacao"] = melhor_ref[ident]
        try:
            fontes["heurística"] = O.custo(heuristica_classica(ctx.S, O, ctx.sis.arvore(q), cat), cat)
        except HeuristicaNaoAplica:
            pass
        pd = programacao_dinamica(ctx.S, O, ctx.sis.arvore(q), cat)
        if pd["ok"]:
            fontes["prog. dinâmica + encosta"] = pd["custo"]
        origem, b = min(fontes.items(), key=lambda kv: kv[1])
        R["melhor_conhecido"] = b
        R["melhor_conhecido_fontes"] = fontes
        reg.passo(f"melhor conhecido para {ident}: {num(b)} (de: {origem}; candidatos: "
                  + "; ".join(f"{k} {num(v)}" for k, v in fontes.items()) + ")")
        for nome, grade in R["grades"].items():
            linhas = []
            for c_ in grade:
                ex = c_["execucoes"]
                cs = [d["custo_otim"] for d in ex]
                rs = resumo(cs)
                c_["resumo"] = {"custo": rs, "razao_mediana_melhor": rs["mediana"] / b,
                                "taxa_sucesso": sum(1 for x in cs if x <= b * 1.001) / len(cs),
                                "geracao_do_melhor": st.median(d["geracao_do_melhor"] for d in ex),
                                "geracao_95": st.median(d["geracao_95"] for d in ex),
                                "avaliacoes_ate_melhor": st.median(d["avaliacoes_ate_melhor"] for d in ex),
                                "avaliacoes_total": st.median(d["avaliacoes_total"] for d in ex),
                                "tempo_s": st.median(d["tempo_s"] for d in ex)}
                r_ = c_["resumo"]
                v = c_["valor"]
                linhas.append([f"{num(v[0], 1)}/{num(v[1], 1)}" if isinstance(v, list) else v, num(rs["mediana"]),
                               f"{num(rs['q1'])}–{num(rs['q3'])}", num(r_["razao_mediana_melhor"], 3),
                               pct(r_["taxa_sucesso"], 0), num(r_["geracao_do_melhor"], 1), num(r_["geracao_95"], 1),
                               num(r_["avaliacoes_ate_melhor"]), num(r_["avaliacoes_total"]), num(r_["tempo_s"], 1)])
            reg.tabela([{"populacao": "população", "geracoes": "gerações", "operadores": "cx/mut"}[nome],
                        "custo mediano", "1º–3º quartil", "÷ melhor", "sucesso", "ger. do melhor", "ger. 95%",
                        "aval. até melhor", "aval. totais", "tempo (s)"], linhas,
                       f"{ident} ({forma}): efeito de {nome} (original: {num(R['custo_original'])}; melhor conhecido: {num(b)})")
        arq.salvar("parametros.json", res)


def _log_config(reg, rotulo, execs, ok_):
    cs = [d["custo_otim"] for d in execs]
    reg.resultado(f"{rotulo}: custo mediano {num(st.median(cs))} (mín {num(min(cs))}, máx {num(max(cs))}); "
                  f"melhor na geração {num(st.median(d['geracao_do_melhor'] for d in execs), 1)} (mediana); "
                  f"{num(st.median(d['avaliacoes_total'] for d in execs))} avaliações; "
                  f"{num(st.median(d['tempo_s'] for d in execs), 1)} s; melhor expressão verificada: {'sim' if ok_ else 'NÃO'}")
