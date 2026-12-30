"""Transforma o CSV enviado em um banco SQLite temporário, em memória e só de leitura."""
import io
import re
import sqlite3
import unicodedata

import pandas as pd

MAX_REGISTROS = 5000
MAX_COLUNAS = 30
MAX_VALORES = 15        # até aqui, a IA recebe todos os valores distintos da coluna
MAX_BYTES_CELULA = 1_000_000

INTEIRO = re.compile(r"-?(0|[1-9]\d{0,14})")  # zero à esquerda (código, CEP) fica texto
NUMERO_BR = re.compile(r"-?(\d{1,15}|\d{1,3}(\.\d{3})+)(,\d+)?")   # 1.234,56
NUMERO_US = re.compile(r"-?(\d{1,15}|\d{1,3}(,\d{3})+)(\.\d+)?")   # 1,234.56
DATA_BR = re.compile(r"\d{2}/\d{2}/\d{4}")


def ler_csv(conteudo):
    """Bytes do CSV -> DataFrame com números e datas convertidos. ValueError se inválido."""
    try:
        texto = conteudo.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = conteudo.decode("latin-1")  # comum em CSV salvo pelo Excel
    cabecalho = texto.lstrip().split("\n", 1)[0]
    separador = max(",;\t|", key=cabecalho.count)
    df = pd.read_csv(io.StringIO(texto), sep=separador, dtype=str, index_col=False,
                     skipinitialspace=True, nrows=MAX_REGISTROS + 1)
    if df.empty:
        raise ValueError("o arquivo não tem registros.")
    if len(df) > MAX_REGISTROS:
        raise ValueError(f"o limite é de {MAX_REGISTROS} registros.")
    if len(df.columns) > MAX_COLUNAS:
        raise ValueError(f"o limite é de {MAX_COLUNAS} colunas.")
    return pd.DataFrame({c: _converter(df[c], separador) for c in df.columns})


def _converter(coluna, separador):
    """Só converte se TODOS os valores preenchidos seguirem o mesmo formato."""
    valores = coluna.str.strip()
    preenchidos = valores.dropna()
    if preenchidos.empty:
        return valores.astype(object)
    if all(DATA_BR.fullmatch(v) for v in preenchidos):
        datas = pd.to_datetime(valores, format="%d/%m/%Y", errors="coerce")
        if datas.notna().sum() == len(preenchidos):
            return datas.dt.strftime("%Y-%m-%d").astype(object)
    sem_moeda = preenchidos.str.replace(r"^R\$\s*", "", regex=True)
    br = (NUMERO_BR, lambda v: float(v.replace(".", "").replace(",", ".")))
    us = (NUMERO_US, lambda v: float(v.replace(",", "")))
    zero_a_esquerda = any(re.match(r"-?0\d", v) for v in sem_moeda)
    formatos = [(INTEIRO, int)]
    if not zero_a_esquerda:
        formatos += [us, br] if separador == "," else [br, us]
    for padrao, conversor in formatos:
        if all(padrao.fullmatch(v) for v in sem_moeda):
            return sem_moeda.map(conversor).astype(object).reindex(valores.index)
    return valores.astype(object)


def _nome_sql(original, usados):
    """'Valor Total (R$)' -> 'valor_total_r'."""
    ascii_ = unicodedata.normalize("NFKD", str(original)).encode("ascii", "ignore").decode()
    nome = re.sub(r"\W+", "_", ascii_.lower()).strip("_")[:40] or "coluna"
    if nome[0].isdigit():
        nome = f"c_{nome}"
    base, n = nome, 2
    while nome in usados:
        nome, n = f"{base}_{n}", n + 1
    usados.add(nome)
    return nome


def _resumir(valor):
    return " ".join(str(valor).split())[:40]  # sem quebra de linha: vai em um comentário


def descrever(df):
    """CREATE TABLE com um comentário por coluna; é este texto que a IA recebe."""
    usados, linhas = set(), []
    for i, original in enumerate(df.columns):
        valores = df[original].dropna()
        if len(valores) and all(isinstance(v, int) for v in valores):
            tipo, nota = "INTEGER", ""
        elif len(valores) and all(isinstance(v, (int, float)) for v in valores):
            tipo, nota = "REAL", ""
        else:
            distintos = list(dict.fromkeys(valores))
            tipo = "TEXT"
            nota = ("; valores: " + ", ".join(map(_resumir, distintos))
                    if len(distintos) <= MAX_VALORES
                    else "; exemplos: " + ", ".join(map(_resumir, distintos[:3])))
        virgula = "," if i < len(df.columns) - 1 else ""
        linhas.append(f'    "{_nome_sql(original, usados)}" {tipo}{virgula}'
                      f"  -- coluna original: {_resumir(original)}{nota}")
    return "CREATE TABLE dados (\n" + "\n".join(linhas) + "\n)"


def abrir_banco(criar_tabela, linhas):
    """Cria o banco em memória, preenche e tranca. Some quando a conexão fecha."""
    con = sqlite3.connect(":memory:")
    con.execute(criar_tabela)
    tabela = con.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchone()[0]
    marcas = ", ".join("?" * len(linhas[0]))
    con.executemany(f'INSERT INTO "{tabela}" VALUES ({marcas})', linhas)
    con.commit()
    con.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BYTES_CELULA)
    con.set_authorizer(_so_leitura)
    return con


def linhas_de(df):
    return [[None if pd.isna(v) else v for v in linha]
            for linha in df.itertuples(index=False, name=None)]


PERMITIDAS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
              sqlite3.SQLITE_RECURSIVE}


def _so_leitura(acao, *_):
    """Segunda trava: o próprio SQLite nega tudo que não seja leitura."""
    return sqlite3.SQLITE_OK if acao in PERMITIDAS else sqlite3.SQLITE_DENY
