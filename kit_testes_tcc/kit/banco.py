# -*- coding: utf-8 -*-
"""
banco.py — acesso ao PostgreSQL.

O banco é usado SÓ para três coisas, todas de leitura:
  1. tirar as estatísticas do catálogo (nº de tuplas e valores distintos por coluna,
     de pg_class e pg_stats, depois de um ANALYZE);
  2. contar linhas reais (resultado de cada consulta e de cada filtro), para conferir
     as estimativas de cardinalidade do modelo de custo;
  3. registrar versão e configuração do servidor.
Nenhuma expressão otimizada é executada no PostgreSQL (o TCC não converte a álgebra de
volta para SQL).

Duas formas de conexão, escolhidas automaticamente:
  • psycopg2 (preferida):  pip install psycopg2-binary
  • psql (reserva): se o psycopg2 não estiver instalado mas o programa `psql` estiver
    no PATH, as consultas são enviadas a ele. Funciona igual, só é um pouco mais lento.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess


def _literal(v):
    """Valor Python → literal SQL (usado só no modo psql)."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


class Banco:
    def __init__(self, args, registro):
        self.args = args
        self.reg = registro
        self.modo = None
        try:
            import psycopg2  # noqa: F401
            self._conecta_psycopg2()
        except UnicodeDecodeError:
            # O servidor recusou a conexão e mandou o motivo em português (com acento, em
            # Latin-1); o psycopg2 no Windows não consegue decodificar e esconde a mensagem.
            raise SystemExit(
                "O PostgreSQL recusou a conexão, mas a mensagem de erro veio acentuada e o psycopg2\n"
                "não conseguiu lê-la. As causas mais comuns são:\n"
                f"  1) senha errada para o usuário '{args.user}' (confira --password);\n"
                f"  2) não existe banco chamado '{args.dbname}' (confira --dbname; no pgAdmin, veja a\n"
                "     lista em Servers > PostgreSQL > Databases).\n"
                "Para ver a mensagem real, conecte pelo psql com os mesmos dados, por exemplo:\n"
                f"  & \"C:\\Program Files\\PostgreSQL\\16\\bin\\psql.exe\" -U {args.user} -d {args.dbname}\n"
                "Para o psycopg2 passar a mostrar as mensagens, rode uma vez no pgAdmin (como postgres):\n"
                "  ALTER SYSTEM SET lc_messages = 'C';  SELECT pg_reload_conf();")
        except ImportError:
            if not shutil.which("psql"):
                raise SystemExit("Não encontrei o psycopg2 nem o programa psql.\n"
                                 "Instale o psycopg2:  pip install psycopg2-binary")
            self.modo = "psql"
            self.valor("SELECT 1")          # testa a conexão já agora
        self.exec(f"SET statement_timeout = '{int(args.timeout)}s'")
        self.reg.ok(f"conectado ao banco '{args.dbname}' em {args.host}:{args.port} "
                    f"como '{args.user}' (via {self.modo}); tempo máximo por consulta: {args.timeout} s")

    # -- conexões ------------------------------------------------------------------
    def _conecta_psycopg2(self):
        import psycopg2
        a = self.args
        kw = dict(host=a.host, port=a.port, dbname=a.dbname, user=a.user, password=a.password)
        try:
            # gssencmode=disable evita um erro do psycopg2 no Windows com nomes de usuário acentuados
            self.conn = psycopg2.connect(gssencmode="disable", **kw)
        except Exception as e:
            if "gssencmode" not in str(e).lower():
                raise
            self.conn = psycopg2.connect(**kw)
        self.conn.autocommit = True
        self.modo = "psycopg2"

    def reconectar(self):
        if self.modo == "psycopg2":
            try:
                self.conn.close()
            except Exception:
                pass
            self._conecta_psycopg2()
            self.exec(f"SET statement_timeout = '{int(self.args.timeout)}s'")

    def _psql(self, sql):
        a = self.args
        env = dict(os.environ)
        if a.password:
            env["PGPASSWORD"] = a.password
        cmd = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-h", a.host, "-p", str(a.port),
               "-U", a.user, "-d", a.dbname]
        pre = f"SET statement_timeout = '{int(a.timeout)}s';\n"
        # cada linha do resultado sai como JSON, para não haver problema com separadores
        corpo = sql.strip().rstrip(";")
        if corpo.upper().startswith(("SELECT", "WITH")):
            corpo = f"SELECT row_to_json(_r)::text FROM ({corpo}) AS _r"
        p = subprocess.run(cmd, input=pre + corpo + ";\n", text=True, capture_output=True, env=env)
        if p.returncode != 0:
            raise RuntimeError(p.stderr.strip() or "erro no psql")
        out = []
        for l in p.stdout.splitlines():
            l = l.strip()
            if l.startswith("{"):
                out.append(tuple(json.loads(l).values()))
        return out

    @staticmethod
    def _aplica(sql, params):
        if not params:
            return sql
        return sql.replace("%s", "{}").format(*[_literal(p) for p in params])

    # -- API usada pelas etapas ------------------------------------------------------
    def exec(self, sql):
        if self.modo == "psycopg2":
            with self.conn.cursor() as c:
                c.execute(sql)
        else:
            self._psql(sql)

    def linhas(self, sql, params=None):
        if self.modo == "psycopg2":
            with self.conn.cursor() as c:
                c.execute(sql, params)
                return c.fetchall()
        return self._psql(self._aplica(sql, params))

    def valor(self, sql, params=None):
        r = self.linhas(sql, params)
        return r[0][0] if r else None
