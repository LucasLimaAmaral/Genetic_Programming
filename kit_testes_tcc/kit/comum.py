# -*- coding: utf-8 -*-
"""
comum.py — peças usadas por todas as etapas do kit:

  • Registro ........ o "diário" da bateria. Tudo o que o kit faz e mede é escrito
                      em resultados/log.txt, com data e hora, e um resumo vai para a tela.
  • salvar/carregar . gravação dos resultados em JSON (um arquivo por etapa).
  • num, pct, razao . formatação de números no padrão brasileiro, para o log ficar legível.

Por que um registro tão detalhado? Porque o TCC precisa explicar COMO cada número
foi obtido. Cada linha do log diz o que foi executado, com quais parâmetros, e qual
foi o resultado. Quem lê o log consegue refazer o raciocínio sem abrir o código.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import sys


# ════════════════════════════════════════════════════════════════════════════════════
# Formatação de números (padrão brasileiro: 1.234.567,8)
# ════════════════════════════════════════════════════════════════════════════════════

def num(x, casas=None):
    """Número legível. Inteiros grandes com separador de milhar; valores muito grandes
    em notação científica (ex.: 1,30 × 10⁹), que é como aparecem custos de produtos
    cartesianos."""
    if x is None:
        return "—"
    if isinstance(x, bool):
        return "sim" if x else "não"
    try:
        x = float(x)
    except (TypeError, ValueError):
        return str(x)
    if math.isinf(x) or math.isnan(x):
        return str(x)
    if abs(x) >= 1e9:
        m, e = f"{x:.2e}".split("e")
        return f"{m.replace('.', ',')} × 10^{int(e)}"
    if casas is None:
        casas = 0 if abs(x) >= 100 or x == int(x) else (1 if abs(x) >= 10 else 2)
    s = f"{x:,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_p(p):
    """p-valor legível: 0,0312 ou 3,1 × 10^-5 (nunca 0,0000)."""
    if p is None:
        return "—"
    if p >= 0.001:
        return num(p, 4)
    m, e = f"{p:.1e}".split("e")
    return f"{m.replace('.', ',')} × 10^{int(e)}"


def pct(x, casas=1):
    return "—" if x is None else num(100 * x, casas) + "%"


def razao(a, b):
    """a ÷ b, protegido contra divisão por zero."""
    if a is None or b is None or b == 0:
        return None
    return a / b


def txt_razao(a, b):
    r = razao(a, b)
    return "—" if r is None else ("÷" + num(r, 1 if r < 100 else 0))


def agora():
    return dt.datetime.now().isoformat(timespec="seconds")


def sha256(caminho):
    with open(caminho, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ════════════════════════════════════════════════════════════════════════════════════
# Registro (log)
# ════════════════════════════════════════════════════════════════════════════════════

class Registro:
    """Escreve o diário da bateria.

    Níveis de mensagem:
      secao()     abre uma etapa: título, objetivo do TCC que ela atende e método
      passo()     uma ação que vai ser executada agora ("→ Otimizando Q3 ...")
      resultado() um número obtido ("  • custo 1,2 × 10^8 → 4.512")
      detalhe()   informação miúda (curvas por geração, expressões completas);
                  vai SEMPRE para o log.txt e só vai para a tela com --detalhado
      aviso()     algo que merece atenção (resultado inesperado, etapa pulada)
      tabela()    tabela de texto alinhada, para resumir uma etapa

    Todas as mensagens vão para resultados/log.txt com data e hora completas.
    """

    def __init__(self, pasta, detalhado=False):
        self.pasta = pasta
        self.detalhado = detalhado
        os.makedirs(pasta, exist_ok=True)
        self.arquivo = os.path.join(pasta, "log.txt")

    # -- escrita bruta -------------------------------------------------------------
    def _escreve(self, texto, tela=True):
        hora = dt.datetime.now().strftime("%H:%M:%S")
        linhas = str(texto).splitlines() or [""]
        if tela:
            for l in linhas:
                print(f"[{hora}] {l}", flush=True)
        with open(self.arquivo, "a", encoding="utf-8") as f:
            for l in linhas:
                f.write(f"[{agora()}] {l}\n")

    # -- níveis ----------------------------------------------------------------------
    def secao(self, titulo, objetivo=None, metodo=None):
        barra = "═" * 88
        self._escreve("")
        self._escreve(barra)
        self._escreve(f"ETAPA: {titulo}")
        if objetivo:
            self._escreve(f"Objetivo do TCC atendido: {objetivo}")
        if metodo:
            self._escreve("Como esta etapa mede:" if objetivo else "Detalhes:")
            for l in metodo.strip().splitlines():
                self._escreve("   " + l.strip())
        self._escreve(barra)

    def subsecao(self, titulo):
        self._escreve("")
        self._escreve(f"── {titulo} " + "─" * max(0, 84 - len(titulo)))

    def passo(self, msg):
        self._escreve(f"→ {msg}")

    def resultado(self, msg):
        self._escreve(f"   • {msg}")

    def detalhe(self, msg):
        for l in str(msg).splitlines():
            self._escreve(f"      {l}", tela=self.detalhado)

    def aviso(self, msg):
        self._escreve(f"   ⚠ {msg}")

    def erro(self, msg):
        self._escreve(f"   ✗ {msg}")

    def ok(self, msg):
        self._escreve(f"   ✓ {msg}")

    def tabela(self, cabecalho, linhas, titulo=None):
        """Tabela de texto com colunas alinhadas (números à direita)."""
        linhas = [[("" if c is None else str(c)) for c in l] for l in linhas]
        cab = [str(c) for c in cabecalho]
        larg = [max([len(cab[i])] + [len(l[i]) for l in linhas]) for i in range(len(cab))]

        def numerica(i):
            # coluna numérica = toda célula não vazia começa com dígito (depois de ÷, ≈ etc.)
            return bool(linhas) and all(
                l[i].strip() in ("", "—") or l[i].strip().lstrip("÷×~≈<>+-").lstrip()[:1].isdigit()
                for l in linhas)
        alinha = [str.rjust if numerica(i) else str.ljust for i in range(len(cab))]
        if titulo:
            self._escreve("")
            self._escreve(f"   {titulo}")
        sep = "   +" + "+".join("-" * (w + 2) for w in larg) + "+"
        self._escreve(sep)
        self._escreve("   | " + " | ".join(c.ljust(larg[i]) for i, c in enumerate(cab)) + " |")
        self._escreve(sep)
        for l in linhas:
            self._escreve("   | " + " | ".join(alinha[i](c, larg[i]) for i, c in enumerate(l)) + " |")
        self._escreve(sep)


# ════════════════════════════════════════════════════════════════════════════════════
# Arquivos de resultado
# ════════════════════════════════════════════════════════════════════════════════════

class Arquivos:
    """Lê e grava os JSON de resultado na pasta da bateria. A gravação é atômica
    (escreve num .tmp e renomeia), para um arquivo nunca ficar pela metade se a
    bateria for interrompida."""

    def __init__(self, pasta):
        self.pasta = pasta
        os.makedirs(pasta, exist_ok=True)

    def caminho(self, nome):
        return os.path.join(self.pasta, nome)

    def salvar(self, nome, obj):
        tmp = self.caminho(nome + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1, default=_json_padrao)
        os.replace(tmp, self.caminho(nome))

    def carregar(self, nome, padrao=None):
        try:
            with open(self.caminho(nome), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return padrao

    def existe(self, nome):
        return os.path.exists(self.caminho(nome))

    def apagar(self, nome):
        if self.existe(nome):
            os.remove(self.caminho(nome))

    def salvar_texto(self, nome, texto):
        with open(self.caminho(nome), "w", encoding="utf-8") as f:
            f.write(texto)


def _json_padrao(o):
    if isinstance(o, (set, frozenset)):
        return sorted(o, key=str)
    if hasattr(o, "isoformat"):
        return o.isoformat()
    try:
        return float(o)          # Decimal etc.
    except Exception:
        return str(o)


def avisar_python_antigo():
    if sys.version_info < (3, 9):
        raise SystemExit("O kit precisa do Python 3.9 ou mais novo.")
