"""Conversar com dados (text-to-SQL): pergunta em português -> SQL -> resultado.

A IA só ESCREVE a consulta. Quem valida (só leitura) e executa é este código.

Uso: C:\\venvs\\dados\\Scripts\\python.exe dados.py
"""
import csv
import os
import random
import re
import sqlite3
import sys
import time
from contextlib import closing
from html import escape
from pathlib import Path

import anthropic
from dotenv import load_dotenv

# ---------------------------------------------------------------- configuração
PERGUNTAS = [
    "Qual categoria vendeu mais no Sudeste?",
    "Qual foi o faturamento por mês?",
    "Quais são os 5 produtos com maior quantidade vendida?",
    "Qual é o valor médio por venda em cada região, do maior para o menor?",
]

MODELO = "claude-haiku-5-5"

PASTA = Path(__file__).resolve().parent
ARQ_CSV = PASTA / "vendas.csv"
ARQ_DB = PASTA / "vendas.db"
ARQ_HTML = PASTA / "resultado.html"
ARQ_PNG = PASTA / "evidencias" / "conversar-com-dados.png"

MAX_LINHAS = 50      # máximo de linhas mostradas por consulta
MAX_SEGUNDOS = 5     # consulta mais lenta que isso é interrompida

# ------------------------------------------------------------ dados fictícios
# produto: (categoria, preço unitário de referência em R$)
PRODUTOS = {
    "Notebook": ("Eletrônicos", 3500), "Fone de ouvido": ("Eletrônicos", 200),
    "Monitor": ("Eletrônicos", 900), "Cadeira": ("Móveis", 650),
    "Mesa": ("Móveis", 800), "Estante": ("Móveis", 450),
    "Caderno": ("Papelaria", 25), "Caneta": ("Papelaria", 5),
    "Mochila": ("Papelaria", 150),
}
CATEGORIAS = sorted({categoria for categoria, _ in PRODUTOS.values()})
REGIOES = ["Norte", "Nordeste", "Centro-Oeste", "Sudeste", "Sul"]
MESES = [f"2025-{m:02d}" for m in range(1, 13)]
VENDAS_POR_MES = 8   # 12 meses x 8 = 96 registros
COLUNAS = ["produto", "categoria", "regiao", "mes", "valor", "quantidade"]

# O SQLite guarda os comentários junto com a tabela, então eles vão no schema
# que a IA recebe: é assim que ela sabe o que cada coluna significa.
CRIAR_TABELA = f"""CREATE TABLE vendas (  -- cada linha é uma venda
    produto TEXT,        -- valores: {", ".join(PRODUTOS)}
    categoria TEXT,      -- valores: {", ".join(CATEGORIAS)}
    regiao TEXT,         -- valores: {", ".join(REGIOES)}
    mes TEXT,            -- formato AAAA-MM, de {MESES[0]} a {MESES[-1]}
    valor REAL,          -- valor TOTAL da venda em R$ (já multiplicado pela quantidade)
    quantidade INTEGER   -- unidades vendidas
)"""


def gerar_linhas():
    sorteio = random.Random(42)  # semente fixa: os dados são sempre os mesmos
    linhas = []
    for mes in MESES:
        for _ in range(VENDAS_POR_MES):
            produto = sorteio.choice(list(PRODUTOS))
            categoria, preco = PRODUTOS[produto]
            quantidade = sorteio.randint(1, 20)
            valor = round(preco * quantidade * sorteio.uniform(0.9, 1.1), 2)
            linhas.append([produto, categoria, sorteio.choice(REGIOES),
                           mes, valor, quantidade])
    return linhas


def gerar_csv():
    with ARQ_CSV.open("w", newline="", encoding="utf-8") as f:
        escritor = csv.writer(f)
        escritor.writerow(COLUNAS)
        escritor.writerows(gerar_linhas())


def criar_banco():
    """Único ponto do programa que escreve no banco; a IA não participa."""
    with ARQ_CSV.open(encoding="utf-8", newline="") as f:
        linhas = [[linha[c] for c in COLUNAS] for linha in csv.DictReader(f)]
    with closing(sqlite3.connect(ARQ_DB)) as con, con:
        con.execute("DROP TABLE IF EXISTS vendas")
        con.execute(CRIAR_TABELA)
        con.executemany("INSERT INTO vendas VALUES (?, ?, ?, ?, ?, ?)", linhas)
    return len(linhas)


def abrir_somente_leitura():
    """Segunda trava: nesta conexão o próprio SQLite recusa qualquer escrita."""
    return sqlite3.connect(ARQ_DB.as_uri() + "?mode=ro", uri=True)


def ler_schema(con):
    return "\n\n".join(sql for (sql,) in con.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table'"))


# ------------------------------------------------------- IA: pergunta -> SQL
INSTRUCOES = """Você traduz perguntas em português para SQL do SQLite.

Schema do banco:
{schema}

Regras:
- Responda SOMENTE com a consulta SQL, sem explicação e sem markdown.
- Uma única consulta, só de leitura, começando com SELECT (não comece com WITH).
- Use apenas as tabelas e colunas do schema.
- "Faturamento" e "vendeu mais" significam a soma do valor em dinheiro, a menos que \
a pergunta fale em quantidade ou unidades.
- Dê apelidos claros em português às colunas calculadas.
- Arredonde valores em R$ para 2 casas decimais.
- Se a pergunta não puder ser respondida com uma leitura destas tabelas, responda \
apenas SEM_RESPOSTA."""


class ErroGeracao(Exception):
    """A IA respondeu, mas sem uma consulta aproveitável."""


def gerar_sql(cliente, schema, pergunta):
    resposta = cliente.messages.create(
        model=MODELO,
        max_tokens=2048,  # teto de custo; inclui o raciocínio interno do modelo
        output_config={"effort": "low"},  # tarefa simples: resposta enxuta
        system=INSTRUCOES.format(schema=schema),
        messages=[{"role": "user", "content": pergunta}],
    )
    if resposta.stop_reason != "end_turn":
        raise ErroGeracao(f"A IA não concluiu a resposta ({resposta.stop_reason}).")
    texto = "".join(b.text for b in resposta.content if b.type == "text").strip()
    # Se vier dentro de ```sql ... ```, fica só o conteúdo.
    cercado = re.fullmatch(r"```(?:sql)?\s*(.*?)\s*```", texto, re.S | re.I)
    texto = cercado.group(1) if cercado else texto
    if not texto:
        raise ErroGeracao("A IA não devolveu nenhuma consulta.")
    if texto.strip(".;` ") == "SEM_RESPOSTA":
        raise ErroGeracao("Esta pergunta não pode ser respondida lendo estes dados. "
                          "Tente citar as colunas da tabela.")
    return texto


# ------------------------------------------------------ segurança: só leitura
PROIBIDOS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|REPLACE\s+INTO|"
    r"ATTACH|DETACH|PRAGMA|VACUUM|REINDEX)\b", re.I)
TEXTOS_E_COMENTARIOS = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", re.S)


def validar_somente_leitura(sql):
    """Devolve None se a consulta pode rodar, ou o motivo da recusa."""
    # Ignora textos entre aspas e comentários: WHERE produto = 'Drop' é legítimo,
    # e um comentário não pode esconder um comando.
    limpa = TEXTOS_E_COMENTARIOS.sub(
        lambda m: " " if m[0].startswith(("--", "/*")) else " ? ", sql)
    limpa = limpa.strip().rstrip(";").strip()
    if ";" in limpa:
        return "há mais de um comando na mesma consulta."
    proibido = PROIBIDOS.search(limpa)
    if proibido:
        return f"contém o comando proibido {proibido.group(1).upper()}."
    if not re.match(r"SELECT\b", limpa, re.I):
        return "não começa com SELECT."
    return None


def executar(con, sql):
    limite = time.monotonic() + MAX_SEGUNDOS
    con.set_progress_handler(lambda: time.monotonic() > limite, 10_000)
    try:
        cursor = con.execute(sql)
        colunas = [c[0] for c in cursor.description]
        linhas = cursor.fetchmany(MAX_LINHAS + 1)
    finally:
        con.set_progress_handler(None, 0)
    return colunas, linhas


def responder(cliente, con, schema, pergunta):
    """Pergunta -> SQL -> validação -> resultado."""
    r = {"pergunta": pergunta, "sql": "", "erro": None, "colunas": [], "linhas": [],
         "cortado": False}
    try:
        r["sql"] = gerar_sql(cliente, schema, pergunta)
        motivo = validar_somente_leitura(r["sql"])
        if motivo:
            r["erro"] = f"CONSULTA RECUSADA (só leitura é permitida): {motivo}"
            return r
        r["colunas"], linhas = executar(con, r["sql"])
        r["linhas"], r["cortado"] = linhas[:MAX_LINHAS], len(linhas) > MAX_LINHAS
    except ErroGeracao as e:
        r["erro"] = str(e)
    except sqlite3.Error as e:
        if "interrupted" in str(e):
            r["erro"] = f"Consulta interrompida: passou de {MAX_SEGUNDOS} segundos."
        else:
            r["erro"] = f"SQL inválida, o banco não conseguiu executar: {e}"
    return r


# ---------------------------------------------------------------------- saída
def formatar(v):
    if v is None:
        return "-"
    if isinstance(v, float):  # 1234.5 -> 1.234,50
        return f"{v:,.2f}".translate(str.maketrans(",.", ".,"))
    return str(v)


def mostrar_no_terminal(n, r):
    print(f"\n{'=' * 70}\n{n}. {r['pergunta']}\n\nSQL gerada:\n{r['sql'] or '(nenhuma)'}\n")
    if r["erro"]:
        print(f"[!] {r['erro']}")
        return
    if not r["linhas"]:
        print("A consulta rodou, mas não encontrou registros.")
        return
    tabela = [r["colunas"]] + [[formatar(v) for v in linha] for linha in r["linhas"]]
    larguras = [max(len(linha[i]) for linha in tabela) for i in range(len(r["colunas"]))]
    for i, linha in enumerate(tabela):
        print("  ".join(c.ljust(w) for c, w in zip(linha, larguras)).rstrip())
        if i == 0:
            print("  ".join("-" * w for w in larguras))
    if r["cortado"]:
        print(f"(mostrando só as primeiras {MAX_LINHAS} linhas)")


def gerar_html(resultados, total):
    blocos = []
    for n, r in enumerate(resultados, 1):
        if r["erro"]:
            saida = f'<p class="erro">{escape(r["erro"])}</p>'
        elif not r["linhas"]:
            saida = "<p>A consulta rodou, mas não encontrou registros.</p>"
        else:
            cabecalho = "".join(f"<th>{escape(c)}</th>" for c in r["colunas"])
            corpo = "".join(
                "<tr>" + "".join(
                    f'<td{" class=num" if isinstance(v, (int, float)) else ""}>'
                    f"{escape(formatar(v))}</td>" for v in linha) + "</tr>"
                for linha in r["linhas"])
            saida = f"<table><tr>{cabecalho}</tr>{corpo}</table>"
            if r["cortado"]:
                saida += f"<p>Mostrando só as primeiras {MAX_LINHAS} linhas.</p>"
        blocos.append(f"""<section><h2>{n}. {escape(r["pergunta"])}</h2>
<h3>SQL gerada pela IA</h3><pre>{escape(r["sql"] or "(nenhuma)")}</pre>
<h3>Resultado</h3>{saida}</section>""")
    ARQ_HTML.write_text(f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><title>Conversar com dados</title><style>
body {{ font: 16px/1.5 "Segoe UI", sans-serif; color: #1f2933; background: #f3f5f7;
       max-width: 860px; margin: 0 auto; padding: 32px 24px; }}
h1 {{ margin: 0; }} h2 {{ margin: 0 0 12px; font-size: 20px; }}
h3 {{ margin: 16px 0 6px; font-size: 14px; color: #52606d; }}
section {{ background: #fff; border: 1px solid #d9e0e6; border-radius: 8px;
          padding: 20px 24px; margin-top: 20px; }}
pre {{ background: #1f2933; color: #e4e9ee; padding: 14px 16px; border-radius: 6px;
      margin: 0; white-space: pre-wrap; font: 14px/1.5 Consolas, monospace; }}
table {{ border-collapse: collapse; }}
th, td {{ text-align: left; padding: 6px 28px 6px 0; border-bottom: 1px solid #d9e0e6; }}
.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
.erro {{ color: #a61b1b; font-weight: 600; margin: 0; }}
</style></head><body><h1>Conversar com dados</h1>
<p>Pergunta em português, SQL escrita por {escape(MODELO)}, validada (só leitura) e
executada pelo código em um banco SQLite local com {total} vendas fictícias.</p>
{"".join(blocos)}</body></html>""", encoding="utf-8")


def gerar_png():
    from playwright.sync_api import sync_playwright

    ARQ_PNG.parent.mkdir(exist_ok=True)
    with sync_playwright() as p:
        navegador = p.chromium.launch()
        pagina = navegador.new_page(viewport={"width": 920, "height": 800},
                                    device_scale_factor=2)
        pagina.goto(ARQ_HTML.as_uri())
        pagina.screenshot(path=ARQ_PNG, full_page=True)
        navegador.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    load_dotenv(PASTA / ".env")
    if not os.getenv("ANTHROPIC_API_KEY"):
        sys.exit("Falta a chave: copie .env.example para .env e preencha ANTHROPIC_API_KEY.")

    gerar_csv()
    total = criar_banco()
    print(f"Banco criado com {total} vendas fictícias. Modelo: {MODELO}")

    cliente = anthropic.Anthropic()
    resultados = []
    with closing(abrir_somente_leitura()) as con:
        schema = ler_schema(con)
        try:
            for n, pergunta in enumerate(PERGUNTAS, 1):
                r = responder(cliente, con, schema, pergunta)
                mostrar_no_terminal(n, r)
                resultados.append(r)
        except anthropic.AuthenticationError:
            sys.exit("Chave recusada pela API: confira ANTHROPIC_API_KEY no .env.")
        except anthropic.APIStatusError as e:
            sys.exit(f"Erro da API ({e.status_code}): {e.message}")
        except anthropic.APIConnectionError:
            sys.exit("Sem conexão com a API: confira a internet ou o proxy.")

    gerar_html(resultados, total)
    gerar_png()
    print(f"\nEvidência: {ARQ_PNG}")


if __name__ == "__main__":
    main()
