"""App público "Conversar com dados" (text-to-SQL). Para abrir: streamlit run streamlit_app.py

A lógica vem de dados.py (gerar, validar e executar a SQL) e de tabela.py (CSV -> banco).
"""
import os
import threading
from contextlib import closing
from datetime import date

import anthropic
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

import dados
import tabela

# Limites de custo: o app é público e usa a chave de quem publicou.
MAX_POR_SESSAO = 15
MAX_POR_DIA = 300
MAX_PERGUNTA = 300

EXEMPLO, MEU_CSV = "Vendas fictícias (exemplo)", "Meu próprio CSV"


def ler_chave():
    """st.secrets primeiro; no computador, cai para o .env."""
    try:
        return st.secrets["ANTHROPIC_API_KEY"]
    except (KeyError, FileNotFoundError):
        load_dotenv(dados.PASTA / ".env")
        return os.getenv("ANTHROPIC_API_KEY")


@st.cache_resource
def contador_do_dia():
    return {"dia": None, "usos": 0, "trava": threading.Lock()}


def reservar_uso():
    """Conta uma chamada à IA. Devolve o aviso se algum limite foi atingido."""
    if st.session_state.get("usos", 0) >= MAX_POR_SESSAO:
        return f"Limite de {MAX_POR_SESSAO} perguntas por sessão atingido."
    contador = contador_do_dia()
    with contador["trava"]:
        if contador["dia"] != date.today():
            contador["dia"], contador["usos"] = date.today(), 0
        if contador["usos"] >= MAX_POR_DIA:
            return "O limite diário de perguntas deste app foi atingido. Volte amanhã."
        contador["usos"] += 1
    st.session_state["usos"] = st.session_state.get("usos", 0) + 1
    return None


def perguntar(pergunta, criar_tabela, linhas):
    """Roda a POC de verdade. Devolve (resultado, aviso)."""
    chave = ler_chave()
    if not chave:
        return None, "O app está sem a chave da API (ANTHROPIC_API_KEY)."
    aviso = reservar_uso()
    if aviso:
        return None, aviso
    cliente = anthropic.Anthropic(api_key=chave, timeout=30, max_retries=1)
    try:
        with closing(tabela.abrir_banco(criar_tabela, linhas)) as con:
            return dados.responder(cliente, con, dados.ler_schema(con), pergunta), None
    except anthropic.AuthenticationError:
        return None, "A chave da API foi recusada. Avise quem publicou o app."
    except anthropic.RateLimitError:
        return None, "Muitas perguntas ao mesmo tempo. Tente de novo em um minuto."
    except anthropic.APIStatusError as e:
        return None, f"A API da IA devolveu um erro ({e.status_code}). Tente de novo."
    except anthropic.APIConnectionError:
        return None, "Não foi possível falar com a API da IA. Tente de novo."


def md(texto):
    """Evita que o Streamlit leia 'R$ ... R$' como fórmula matemática."""
    return texto.replace("$", "\\$")


def carregar_exemplo():
    st.session_state["fonte"] = EXEMPLO
    st.session_state["pergunta"] = dados.PERGUNTAS[1]


def escolher_dados():
    """Devolve (criar_tabela, linhas, prévia) ou None enquanto não há dados."""
    fonte = st.radio("Dados", [EXEMPLO, MEU_CSV], key="fonte", horizontal=True)
    if fonte == EXEMPLO:
        linhas = dados.gerar_linhas()
        return dados.CRIAR_TABELA, linhas, pd.DataFrame(linhas, columns=dados.COLUNAS)
    arquivo = st.file_uploader(
        f"CSV com cabeçalho na primeira linha (até {tabela.MAX_REGISTROS} registros, "
        f"{tabela.MAX_COLUNAS} colunas e 2 MB)", type="csv")
    st.caption("Não envie dados pessoais ou confidenciais. A IA recebe sua pergunta, os nomes "
               "das colunas e alguns valores de texto delas; o app não grava o arquivo.")
    if not arquivo:
        return None
    try:
        df = tabela.ler_csv(arquivo.getvalue())
    except ValueError as e:
        st.error(md(f"Não consegui ler este CSV: {e}"))
        return None
    return tabela.descrever(df), tabela.linhas_de(df), df


def mostrar_grafico(r):
    """Barras quando a 1ª coluna é texto sem repetição e há uma coluna numérica."""
    linhas = r["linhas"]
    if len(linhas) < 2 or r["cortado"]:
        return
    rotulos = [linha[0] for linha in linhas]
    if not all(isinstance(x, str) for x in rotulos) or len(set(rotulos)) < len(rotulos):
        return
    for i in range(1, len(r["colunas"])):
        valores = [linha[i] for linha in linhas]
        if all(isinstance(v, (int, float)) for v in valores):
            st.bar_chart(pd.DataFrame({"rotulo": rotulos, "valor": valores}),
                         x="rotulo", y="valor", sort=False,
                         x_label=r["colunas"][0], y_label=r["colunas"][i])
            return


def mostrar_resultado(r):
    st.subheader("Resultado")
    st.text(r["pergunta"])
    if r["erro"]:
        st.error(md(r["erro"]))
    elif not r["linhas"]:
        st.info("A consulta rodou, mas não encontrou registros.")
    else:
        mostrar_grafico(r)
        nomes = [c if c not in r["colunas"][:i] else f"{c} ({i + 1})"
                 for i, c in enumerate(r["colunas"])]
        df = pd.DataFrame(r["linhas"], columns=nomes, dtype=object)
        st.dataframe(df.style.format(dados.formatar), hide_index=True)
        if r["cortado"]:
            st.caption(f"Mostrando só as primeiras {dados.MAX_LINHAS} linhas.")
    if r["sql"]:
        st.markdown("**SQL gerada pela IA**")
        st.code(r["sql"], language="sql", wrap_lines=True)


def como_funciona():
    with st.expander("Como funciona"):
        st.markdown(f"""
**Método (text-to-SQL)**
1. A IA (`{dados.MODELO}`) recebe a sua pergunta e a descrição da tabela, não a tabela inteira.
2. Ela escreve uma consulta SQL. Quem faz as contas é o banco, não a IA.
3. O código só aceita consultas de leitura (`SELECT`), e o banco também nega qualquer escrita.
4. A consulta roda em um banco temporário, em memória, descartado em seguida.

**Limites**
- A IA pode entender mal a pergunta. Confira a SQL antes de usar o número.
- Cada pergunta é independente: o app não lembra da anterior.
- Até {MAX_POR_SESSAO} perguntas por sessão, {dados.MAX_LINHAS} linhas por resultado e
  {dados.MAX_SEGUNDOS} segundos por consulta. Há também um limite diário para todo o app.

**Dados**
- O exemplo tem {len(dados.gerar_linhas())} vendas fictícias, geradas por código.
- Com o seu CSV, a IA recebe os nomes das colunas e, das colunas de texto, até
  {tabela.MAX_VALORES} valores (ou 3 exemplos, se houver mais).
""")


def main():
    st.set_page_config(page_title="Conversar com dados")
    st.title("Conversar com dados")
    st.write("Pergunte em português. A IA escreve a consulta SQL, e o app a executa na hora.")
    st.button("Carregar exemplo", on_click=carregar_exemplo)

    escolha = escolher_dados()
    if escolha:
        with st.expander("Ver os dados"):
            st.dataframe(escolha[2], hide_index=True)

    with st.form("formulario", enter_to_submit=False):
        pergunta = st.text_area("Sua pergunta", key="pergunta", max_chars=MAX_PERGUNTA,
                                placeholder=f"Ex.: {dados.PERGUNTAS[0]}").strip()
        enviou = st.form_submit_button("Perguntar", type="primary")

    if enviou:
        st.session_state.pop("resultado", None)
        if not escolha:
            st.warning("Envie um CSV ou escolha as vendas fictícias.")
        elif not pergunta:
            st.warning("Escreva uma pergunta.")
        else:
            with st.spinner("Escrevendo e executando a consulta..."):
                resultado, aviso = perguntar(pergunta, *escolha[:2])
            if aviso:
                st.error(aviso)
            else:
                st.session_state["resultado"] = resultado

    if "resultado" in st.session_state:
        mostrar_resultado(st.session_state["resultado"])
    como_funciona()


if __name__ == "__main__":
    main()
