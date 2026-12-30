# Conversar com dados (text-to-SQL)

App em Streamlit que responde a perguntas em português sobre uma tabela. A IA (Claude Haiku)
escreve a consulta SQL; o código confere se ela é só de leitura e a executa na hora.

## Como testar

1. Clique em **Carregar exemplo** para usar 96 vendas fictícias com uma pergunta pronta,
   ou escolha **Meu próprio CSV** e envie o seu arquivo.
2. Escreva a pergunta e clique em **Perguntar**.
3. Veja o resultado (tabela e, quando faz sentido, gráfico) e a SQL gerada.

Exemplos: "Qual categoria vendeu mais no Sudeste?", "Qual foi o faturamento por mês?".

**Seu CSV:** cabeçalho na primeira linha, até 5.000 registros, 30 colunas e 2 MB. Aceita vírgula
ou ponto e vírgula, números como `1.234,56` e datas como `31/12/2025`.

## Como funciona

1. A IA recebe a pergunta e a descrição da tabela, não a tabela inteira.
2. Ela devolve uma consulta SQL. Quem faz as contas é o SQLite, não a IA.
3. O código recusa tudo que não seja um único `SELECT`.
4. O próprio banco, temporário e em memória, também nega qualquer escrita.

## Limites

- A IA pode entender mal a pergunta. Confira a SQL antes de usar o número.
- Cada pergunta é independente das anteriores.
- 15 perguntas por sessão, 300 por dia em todo o app, 50 linhas por resultado e 5 segundos
  por consulta.

## Dados e privacidade

- As vendas de exemplo são fictícias, geradas por código.
- O app não grava o seu CSV. A API da Anthropic recebe a pergunta, os nomes das colunas e, das
  colunas de texto, até 15 valores (ou 3 exemplos, se houver mais).
- Não envie dados pessoais ou confidenciais.

## Rodar no computador

```
pip install -r requirements.txt
streamlit run streamlit_app.py
```

Copie `.env.example` para `.env` e preencha `ANTHROPIC_API_KEY`. O arquivo `.env` não vai para o
repositório.

Para rodar as perguntas de exemplo no terminal e gerar um PNG, instale `requirements-local.txt`,
rode `playwright install chromium` e depois `python dados.py`.

## Publicar no Streamlit Community Cloud

Crie o app apontando para `streamlit_app.py` e, em **Settings > Secrets**, adicione:

```
ANTHROPIC_API_KEY = "sua-chave"
```
