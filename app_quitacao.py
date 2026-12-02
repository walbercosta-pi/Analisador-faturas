import streamlit as st
import pandas as pd
import pdfplumber
import pytesseract
from pdf2image import convert_from_bytes
from PIL import Image, ImageOps, ImageEnhance
import re
import io
from datetime import datetime

# Configuração da página
st.set_page_config(
    page_title="Analisador Multicredores & Saneamento de Dívidas",
    page_icon="💳",
    layout="wide"
)

# Piso legal de referência (Decreto 11.567/2023 - Mínimo Existencial)
MINIMO_EXISTENCIAL_LEGAL = 600.00


def detectar_banco(texto: str, nome_arquivo: str) -> str:
    """Identifica automaticamente o banco emissor a partir do texto da fatura ou nome do arquivo."""
    base_busca = (texto[:2500] + " " + nome_arquivo).lower()
    bancos = [
        ("Nubank", r"nubank|nu\s*pagamentos"),
        ("Itaú", r"ita[uú]|itaucard|personnalit[eé]"),
        ("Bradesco", r"bradesco|bradescard"),
        ("Banco do Brasil", r"banco\s+do\s+brasil|ourocard|\bbb\b"),
        ("Santander", r"santander|way\s+santander"),
        ("Caixa Econômica", r"caixa\s+econ[oô]mica|\bcaixa\b|elo\s+caixa"),
        ("Banco Inter", r"banco\s+inter|\binter\b"),
        ("C6 Bank", r"c6\s*bank|\bc6\b"),
        ("BTG Pactual", r"btg\s*pactual|\bbtg\b"),
        ("PicPay", r"picpay"),
        ("Mercado Pago", r"mercado\s+pago|mercado\s+livre"),
        ("XP Investimentos", r"banco\s+xp|cart[aã]o\s+xp"),
        ("Sicredi", r"sicredi"),
        ("Sicoob", r"sicoob"),
    ]
    for nome_banco, padrao in bancos:
        if re.search(padrao, base_busca):
            return nome_banco
    return f"Credor ({nome_arquivo[:18]})"


def preprocessar_imagem_ocr(imagem: Image.Image) -> Image.Image:
    """Melhora contraste e converte para escala de cinza para aumentar a precisão do OCR."""
    img_cinza = ImageOps.grayscale(imagem)
    enhancer = ImageEnhance.Contrast(img_cinza)
    return enhancer.enhance(2.0)


def executar_ocr_pdf(arquivo_bytes: bytes, nome_arquivo: str) -> str:
    """Converte páginas do PDF em imagens (300 DPI) e aplica Tesseract OCR em português."""
    texto_ocr = ""
    imagens = convert_from_bytes(arquivo_bytes, dpi=300)
    barra = st.progress(0, text=f"Executando OCR em {nome_arquivo}...")
    total_paginas = len(imagens)

    for idx, img in enumerate(imagens):
        img_tratada = preprocessar_imagem_ocr(img)
        texto_pagina = pytesseract.image_to_string(img_tratada, lang="por", config="--psm 6")
        texto_ocr += f"\n--- Página {idx + 1} (OCR) ---\n" + texto_pagina
        barra.progress((idx + 1) / total_paginas, text=f"OCR {nome_arquivo}: página {idx + 1}/{total_paginas}")

    barra.empty()
    return texto_ocr


def interpretar_texto_fatura(texto_completo: str, metodo_extracao: str, nome_arquivo: str) -> dict:
    """Aplica Regex financeiro sobre o texto extraído e identifica o banco."""
    texto_limpo = re.sub(r'(\d), (\d{2})', r'\1,\2', texto_completo)
    banco_identificado = detectar_banco(texto_limpo, nome_arquivo)

    padrao_total = re.search(
        r'(?:total\s+da\s+fatura|valor\s+total|total\s+a\s+pagar|total\s+desta\s+fatura)[^\d]*R?\$?\s*([\d\.]+,\d{2})',
        texto_limpo, re.IGNORECASE
    )
    padrao_minimo = re.search(
        r'(?:pagamento\s+m[íi]nimo|m[íi]nimo)[^\d]*R?\$?\s*([\d\.]+,\d{2})',
        texto_limpo, re.IGNORECASE
    )
    padrao_juros = re.search(
        r'(?:juros\s+do\s+rotativo|rotativo|encargos)[^\d]*([\d]+,\d{1,2})\s*%',
        texto_limpo, re.IGNORECASE
    )
    parcelas_encontradas = re.findall(
        r'(\d{2})/(\d{2})\s+.*?R?\$?\s*([\d\.]+,\d{2})',
        texto_limpo
    )

    def limpar_valor(match):
        if not match:
            return 0.0
        val_str = match.group(1).replace('.', '').replace(',', '.')
        try:
            return float(val_str)
        except ValueError:
            return 0.0

    valor_total = limpar_valor(padrao_total)
    valor_minimo = limpar_valor(padrao_minimo)

    try:
        taxa_juros = float(padrao_juros.group(1).replace(',', '.')) if padrao_juros else 14.5
    except ValueError:
        taxa_juros = 14.5

    saldo_parcelado_futuro = 0.0
    for atual, total, valor in parcelas_encontradas:
        try:
            restantes = int(total) - int(atual)
            if 0 < restantes <= 48:
                val_float = float(valor.replace('.', '').replace(',', '.'))
                saldo_parcelado_futuro += restantes * val_float
        except ValueError:
            continue

    return {
        "arquivo": nome_arquivo,
        "banco": banco_identificado,
        "texto_bruto": texto_limpo,
        "metodo_extracao": metodo_extracao,
        "valor_total": valor_total,
        "valor_minimo": valor_minimo,
        "taxa_juros_mensal": taxa_juros,
        "saldo_parcelado_futuro": saldo_parcelado_futuro,
    }


def extrair_dados_pdf(arquivo_bytes: bytes, nome_arquivo: str, forcar_ocr: bool = False) -> dict:
    """Extração híbrida: tenta texto nativo e aciona OCR automaticamente se necessário."""
    texto_nativo = ""
    if not forcar_ocr:
        with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
            for pagina in pdf.pages:
                texto_pagina = pagina.extract_text()
                if texto_pagina:
                    texto_nativo += texto_pagina + "\n"

    caracteres_uteis = len(re.sub(r'\s+', '', texto_nativo))
    if caracteres_uteis >= 50 and not forcar_ocr:
        return interpretar_texto_fatura(texto_nativo, "PDF Digital", nome_arquivo)
    else:
        texto_ocr = executar_ocr_pdf(arquivo_bytes, nome_arquivo)
        return interpretar_texto_fatura(texto_ocr, "OCR (PDF Imagem)", nome_arquivo)


def extrair_dados_imagem(arquivo_bytes: bytes, nome_arquivo: str) -> dict:
    """Processa capturas de tela ou fotos de faturas."""
    img = Image.open(io.BytesIO(arquivo_bytes))
    img_tratada = preprocessar_imagem_ocr(img)
    texto_ocr = pytesseract.image_to_string(img_tratada, lang="por", config="--psm 6")
    return interpretar_texto_fatura(texto_ocr, "OCR (Imagem/Print)", nome_arquivo)


def extrair_dados_csv(arquivo_bytes: bytes, nome_arquivo: str) -> dict:
    """Lê faturas exportadas em CSV."""
    df = pd.read_csv(io.BytesIO(arquivo_bytes))
    df.columns = [c.lower().strip() for c in df.columns]

    col_valor = next((c for c in df.columns if 'valor' in c or 'amount' in c or 'value' in c), None)
    if not col_valor:
        raise ValueError(f"Coluna de valores não identificada no CSV '{nome_arquivo}'.")

    if df[col_valor].dtype == object:
        df[col_valor] = (
            df[col_valor]
            .str.replace('R$', '', regex=False)
            .str.replace('.', '', regex=False)
            .str.replace(',', '.')
            .astype(float)
        )

    total = df[df[col_valor] > 0][col_valor].sum()
    return {
        "arquivo": nome_arquivo,
        "banco": detectar_banco(df.to_string(), nome_arquivo),
        "texto_bruto": df.to_string(),
        "metodo_extracao": "Planilha CSV",
        "valor_total": float(total),
        "valor_minimo": float(total * 0.15),
        "taxa_juros_mensal": 14.5,
        "saldo_parcelado_futuro": 0.0,
    }


def calcular_parcela_price(principal: float, taxa_mensal_pct: float, meses: int) -> float:
    """Calcula prestação fixa pela Tabela Price."""
    if principal <= 0:
        return 0.0
    if taxa_mensal_pct == 0:
        return principal / meses
    i = taxa_mensal_pct / 100.0
    return principal * (i * (1 + i)**meses) / ((1 + i)**meses - 1)


def gerar_planejamento_saudavel_texto(
    renda: float,
    custo_essencial: float,
    reserva_dia_a_dia: float,
    crp: float,
    passivo_total: float
) -> str:
    """Gera protocolo personalizado de saúde financeira baseado em Economia Comportamental e BCB/OCDE."""
    data_hoje = datetime.now().strftime("%d/%m/%Y")
    teto_semanal_dia_a_dia = reserva_dia_a_dia / 4.33 if reserva_dia_a_dia > 0 else 0.0
    reserva_emergencia_3m = custo_essencial * 3
    reserva_emergencia_6m = custo_essencial * 6
    aporte_pos_quitacao = crp * 0.60
    lazer_pos_quitacao = crp * 0.40
    meses_colchao_3m = int(reserva_emergencia_3m / aporte_pos_quitacao) + 1 if aporte_pos_quitacao > 0 else 0

    return f"""================================================================================
PROTOCOLO DE SANEAMENTO E PLANEJAMENTO FINANCEIRO SAUDÁVEL
Data de Emissão: {data_hoje}
Embasamento: Economia Comportamental (Thaler/Sunstein), Diretrizes BCB/OCDE e Lei 14.181/2021
================================================================================

1. DIAGNÓSTICO DE EQUILÍBRIO ORÇAMENTÁRIO
--------------------------------------------------------------------------------
• Renda Líquida Mensal Base:              R$ {renda:,.2f}
• Custo de Subsistência Protegido:       R$ {custo_essencial:,.2f} ({(custo_essencial/renda*100 if renda>0 else 0):.1f}% da renda)
• Margem Livre para o Dia a Dia:         R$ {reserva_dia_a_dia:,.2f}/mês (Teto semanal: R$ {teto_semanal_dia_a_dia:,.2f})
• Capacidade Real de Pagamento (CRP):    R$ {crp:,.2f}/mês ({(crp/renda*100 if renda>0 else 0):.1f}% da renda)
• Passivo Total Consolidado Mapeado:     R$ {passivo_total:,.2f}

2. OS 4 PILARES CIENTÍFICOS PARA EVITAR REINCIDÊNCIA EM DÍVIDAS
--------------------------------------------------------------------------------

PILAR 1: CONTABILIDADE MENTAL E SEGREGAÇÃO DE CONTAS (Mental Accounting - R. Thaler)
Estudos demonstram que misturar dinheiro de contas fixas com dinheiro de gastos diários gera
a "ilusão de saldo disponível". Separe o dinheiro no dia em que o salário cair em 3 ambientes:
  [Conta A - Custos Fixos Intocáveis]: Transfira R$ {(custo_essencial - reserva_dia_a_dia):,.2f} imediatamente para
    pagar moradia, alimentação básica, água/luz e saúde. Nunca use cartão de débito dessa conta.
  [Conta B - Fluxo Semanal do Dia a Dia]: Transfira R$ {teto_semanal_dia_a_dia:,.2f} toda segunda-feira.
    Trabalhar com orçamento semanal reduz a exaustão cognitiva e evita que o dinheiro acabe no dia 15.
  [Conta C - Blindagem de Acordos / Reserva]: Transfira R$ {crp:,.2f} no dia do pagamento para honrar
    exclusivamente o plano de quitação (ou formar reserva para acordo à vista).

PILAR 2: ARQUITETURA DE ESCOLHA E PRÉ-COMPROMETIMENTO (Save More Tomorrow)
A força de vontade humana é um recurso finito e falha sob estresse financeiro. Substitua decisões
diárias por regras automáticas:
  • Programe transferências automáticas (Pix agendado) para o mesmo dia do recebimento do salário.
  • Nunca dependa de "guardar o que sobrar no fim do mês" — o cérebro adapta o consumo ao saldo visível.

PILAR 3: DESIGN DE ATRITO CONTRA IMPULSOS E CRÉDITO ROTATIVO (Friction Design)
A facilidade do pagamento digital (1-clique e aproximação) anestesia a "dor do pagamento" (Prelec & Loewenstein):
  • Desative o limite de cheque especial e reduza o limite do cartão de crédito para R$ 0,00 (ou apenas
    o valor exato de assinaturas essenciais cobertas no orçamento).
  • Exclua cartões salvos em aplicativos de delivery, transporte e e-commerce.
  • Regra das 72 Horas: Qualquer compra não prevista acima de R$ 100,00 exige espera obrigatória de
    3 dias antes da decisão. Mais de 70% dos impulsos desaparecem após esse intervalo.

PILAR 4: CONSTRUÇÃO DO COLCHÃO DE LIQUIDEZ (Diretriz OCDE / Banco Central)
A principal causa de retorno ao endividamento após acordos é a ocorrência de um imprevisto médico,
doméstico ou profissional sem reserva líquida:
  • Meta Mínima de Segurança (3 meses de custos essenciais): R$ {reserva_emergencia_3m:,.2f}
  • Meta Ideal de Blindagem (6 meses de custos essenciais):   R$ {reserva_emergencia_6m:,.2f}
  • Transição Pós-Quitação: Assim que liquidar os acordos, redirecione 60% da sua CRP
    (R$ {aporte_pos_quitacao:,.2f}/mês) para Tesouro Selic ou CDB 100% CDI com liquidez diária.
    Você atingirá a meta mínima de 3 meses em aproximadamente {meses_colchao_3m} meses, liberando os
    outros 40% (R$ {lazer_pos_quitacao:,.2f}/mês) para qualidade de vida e lazer sem culpa.

3. CHECKLIST DE MANUTENÇÃO MENSAL (15 MINUTOS)
--------------------------------------------------------------------------------
[ ] Dia do Salário: Executar imediatamente a divisão entre Conta A, Conta B e Conta C.
[ ] Toda Segunda-feira: Conferir o teto semanal de R$ {teto_semanal_dia_a_dia:,.2f} para gastos correntes.
[ ] Regra de Ouro: Jamais contratar novo empréstimo para pagar parcela de acordo anterior.
================================================================================
"""


# ================= INTERFACE DO USUÁRIO =================
st.title("💳 Diagnóstico Multicredores, Rateio & Saúde Financeira")
st.markdown(
    "Consolidação de **cartões de crédito e empréstimos pessoais** com **OCR híbrido**, "
    "**rateio proporcional (Lei nº 14.181/2021)** e **planejamento preventivo validado**."
)

with st.sidebar:
    st.header("1. Orçamento de Sobrevivência")
    renda_liquida = st.number_input("Renda Líquida Mensal (R$)", min_value=0.0, value=4500.0, step=100.0)

    st.subheader("Despesas Essenciais (Intocáveis)")
    moradia = st.number_input("Aluguel / Condomínio / IPTU (R$)", min_value=0.0, value=1200.0, step=50.0)
    alimentacao = st.number_input("Supermercado / Alimentação Básica (R$)", min_value=0.0, value=900.0, step=50.0)
    contas_basicas = st.number_input("Água, Luz, Gás, Internet (R$)", min_value=0.0, value=400.0, step=20.0)
    saude_transporte = st.number_input("Saúde, Remédios e Transporte (R$)", min_value=0.0, value=500.0, step=20.0)
    reserva_dia_a_dia = st.number_input("Margem Livre para Dia a Dia / Imprevistos (R$)", min_value=0.0, value=400.0, step=50.0)

    custos_fixos_basicos = moradia + alimentacao + contas_basicas + saude_transporte
    total_essencial = custos_fixos_basicos + reserva_dia_a_dia
    custo_protegido = max(total_essencial, MINIMO_EXISTENCIAL_LEGAL)
    capacidade_pagamento = max(0.0, renda_liquida - custo_protegido)

    st.divider()
    st.metric("Custo de Subsistência Protegido", f"R$ {custo_protegido:,.2f}")
    st.metric(
        "Capacidade Real de Pagamento (CRP)",
        f"R$ {capacidade_pagamento:,.2f}/mês",
        delta=f"{(capacidade_pagamento/renda_liquida*100):.1f}% da renda" if renda_liquida > 0 else "0%"
    )

# ================= GRÁFICO 1: DIVISÃO DA RENDA MENSAL =================
st.header("1. Painel Visual de Comprometimento da Renda")
col_graf_renda, col_resumo_renda = st.columns([2, 1])

with col_graf_renda:
    st.subheader("Divisão da Renda Líquida Mensal (Essenciais vs. CRP)")
    df_renda_chart = pd.DataFrame({
        "Categoria": [
            "1. Custos Fixos Essenciais",
            "2. Margem Livre (Dia a Dia)",
            "3. Capacidade Real de Pagamento (CRP)"
        ],
        "Valor (R$)": [
            float(custos_fixos_basicos),
            float(reserva_dia_a_dia),
            float(capacidade_pagamento)
        ]
    }).set_index("Categoria")

    st.bar_chart(df_renda_chart, horizontal=True, color="#1f77b4")

with col_resumo_renda:
    st.subheader("Proporção Orçamentária")
    if renda_liquida > 0:
        pct_essencial = min(1.0, custo_protegido / renda_liquida)
        pct_crp = min(1.0, capacidade_pagamento / renda_liquida)
        st.write(f"**Subsistência Protegida:** {pct_essencial*100:.1f}% (R$ {custo_protegido:,.2f})")
        st.progress(pct_essencial)
        st.write(f"**Margem para Credores (CRP):** {pct_crp*100:.1f}% (R$ {capacidade_pagamento:,.2f})")
        st.progress(pct_crp)
        if capacidade_pagamento <= 0:
            st.error("Renda 100% comprometida com subsistência.")
    else:
        st.info("Informe a renda líquida na barra lateral.")

st.divider()

# ================= SEÇÃO 2: UPLOAD DE CARTÕES E OUTRAS DÍVIDAS =================
st.header("2. Levantamento Global de Dívidas de Consumo")

col_up, col_opt = st.columns([3, 1])
with col_up:
    arquivos = st.file_uploader(
        "A) Upload de Faturas de Cartão (PDF nativo, PDF escaneado, Print PNG/JPG ou CSV)",
        type=["pdf", "csv", "png", "jpg", "jpeg"],
        accept_multiple_files=True
    )
with col_opt:
    st.write("")
    st.write("")
    forcar_ocr = st.checkbox("Forçar leitura via OCR", help="Marque se algum PDF tiver fontes ilegíveis na extração padrão.")

registros_faturas = []
auditoria_textos = {}

if arquivos:
    for arq in arquivos:
        bytes_data = arq.read()
        nome_arq = arq.name.lower()
        try:
            if nome_arq.endswith(".pdf"):
                dados = extrair_dados_pdf(bytes_data, arq.name, forcar_ocr=forcar_ocr)
            elif nome_arq.endswith((".png", ".jpg", ".jpeg")):
                dados = extrair_dados_imagem(bytes_data, arq.name)
            else:
                dados = extrair_dados_csv(bytes_data, arq.name)

            registros_faturas.append({
                "Banco / Credor": dados["banco"],
                "Modalidade": "Cartão de Crédito",
                "Origem": dados["arquivo"],
                "Saldo Vencido / Atual (R$)": float(dados["valor_total"]),
                "Saldo Vincendo / Parcelado (R$)": float(dados["saldo_parcelado_futuro"]),
                "Taxa Juros (% a.m.)": float(dados["taxa_juros_mensal"]),
            })
            auditoria_textos[arq.name] = dados["texto_bruto"]
        except Exception as e:
            st.error(f"Erro ao ler **{arq.name}**: {e}")

# Tabela para inserção manual de empréstimos pessoais, cheque especial, carnês, etc.
st.subheader("B) Outras Dívidas de Consumo (Empréstimo Pessoal, Cheque Especial, Crediário/Carnê)")
st.caption(
    "Adicione linhas abaixo para incluir empréstimos pessoais sem garantia real, cheque especial ou crediários. "
    "*(Nota: Dívidas com garantia real como financiamento de veículo/imóvel não entram no rateio da Lei 14.181/2021).* "
)

df_outras_template = pd.DataFrame([
    {
        "Banco / Credor": "Exemplo - Banco X",
        "Modalidade": "Empréstimo Pessoal",
        "Saldo Vencido / Atual (R$)": 0.0,
        "Saldo Vincendo / Parcelado (R$)": 0.0,
        "Taxa Juros (% a.m.)": 5.5
    }
])

df_outras_editado = st.data_editor(
    df_outras_template,
    num_rows="dynamic",
    use_container_width=True,
    hide_index=True,
    column_config={
        "Banco / Credor": st.column_config.TextColumn("Instituição / Credor", required=True),
        "Modalidade": st.column_config.SelectboxColumn(
            "Modalidade",
            options=["Empréstimo Pessoal", "Cheque Especial", "Crediário / Carnê", "Crédito Consignado", "Outro Crédito"],
            required=True
        ),
        "Saldo Vencido / Atual (R$)": st.column_config.NumberColumn("Saldo Atual / Atrasado (R$)", min_value=0.0, step=100.0, format="R$ %.2f"),
        "Saldo Vincendo / Parcelado (R$)": st.column_config.NumberColumn("Parcelas Futuras / Saldo Devedor (R$)", min_value=0.0, step=100.0, format="R$ %.2f"),
        "Taxa Juros (% a.m.)": st.column_config.NumberColumn("Juros (% a.m.)", min_value=0.0, step=0.5, format="%.2f%%"),
    }
)

lista_consolidada = []

if registros_faturas:
    st.subheader("C) Conferência das Faturas de Cartão Extraídas")
    df_cartoes_editado = st.data_editor(
        pd.DataFrame(registros_faturas),
        use_container_width=True,
        hide_index=True,
        column_config={
            "Banco / Credor": st.column_config.TextColumn("Banco / Credor", required=True),
            "Modalidade": st.column_config.TextColumn("Modalidade", disabled=True),
            "Origem": st.column_config.TextColumn("Arquivo", disabled=True),
            "Saldo Vencido / Atual (R$)": st.column_config.NumberColumn("Fatura Atual (R$)", min_value=0.0, step=50.0, format="R$ %.2f"),
            "Saldo Vincendo / Parcelado (R$)": st.column_config.NumberColumn("Parcelas Futuras (R$)", min_value=0.0, step=50.0, format="R$ %.2f"),
            "Taxa Juros (% a.m.)": st.column_config.NumberColumn("Rotativo (% a.m.)", min_value=0.0, step=0.5, format="%.2f%%"),
        }
    )
    lista_consolidada.append(df_cartoes_editado[["Banco / Credor", "Modalidade", "Saldo Vencido / Atual (R$)", "Saldo Vincendo / Parcelado (R$)", "Taxa Juros (% a.m.)"]])

df_outras_validas = df_outras_editado[
    (df_outras_editado["Saldo Vencido / Atual (R$)"].fillna(0) + df_outras_editado["Saldo Vincendo / Parcelado (R$)"].fillna(0)) > 0
].copy()

if not df_outras_validas.empty:
    lista_consolidada.append(df_outras_validas[["Banco / Credor", "Modalidade", "Saldo Vencido / Atual (R$)", "Saldo Vincendo / Parcelado (R$)", "Taxa Juros (% a.m.)"]])

# ================= SEÇÃO 3: CONSOLIDAÇÃO, GRÁFICO DE CREDORES E RATEIO =================
passivo_global = 0.0

if lista_consolidada:
    df_tudo = pd.concat(lista_consolidada, ignore_index=True)
    df_tudo["Dívida Total (R$)"] = df_tudo["Saldo Vencido / Atual (R$)"].fillna(0) + df_tudo["Saldo Vincendo / Parcelado (R$)"].fillna(0)

    df_credores = (
        df_tudo
        .groupby("Banco / Credor", as_index=False)
        .agg({
            "Modalidade": lambda x: " + ".join(sorted(set(x))),
            "Saldo Vencido / Atual (R$)": "sum",
            "Saldo Vincendo / Parcelado (R$)": "sum",
            "Dívida Total (R$)": "sum",
            "Taxa Juros (% a.m.)": "mean"
        })
    )

    total_atual = df_credores["Saldo Vencido / Atual (R$)"].sum()
    total_vincendo = df_credores["Saldo Vincendo / Parcelado (R$)"].sum()
    passivo_global = df_credores["Dívida Total (R$)"].sum()

    if passivo_global > 0:
        df_credores["Peso na Dívida (%)"] = (df_credores["Dívida Total (R$)"] / passivo_global) * 100.0
        df_credores["Teto Mensal Rateado (R$)"] = (df_credores["Dívida Total (R$)"] / passivo_global) * capacidade_pagamento

        st.divider()
        st.header("3. Diagnóstico Consolidado & Rateio Proporcional")

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Credores Consolidados", f"{len(df_credores)} instituição(ões)")
        m2.metric("Exigível Imediato / Atual", f"R$ {total_atual:,.2f}")
        m3.metric("Parcelas Futuras / Saldo", f"R$ {total_vincendo:,.2f}")
        m4.metric("Passivo Global Total", f"R$ {passivo_global:,.2f}")

        # ================= GRÁFICO 2: PESO PERCENTUAL POR CREDOR =================
        df_exibicao_rateio = df_credores[[
            "Banco / Credor",
            "Modalidade",
            "Saldo Vencido / Atual (R$)",
            "Saldo Vincendo / Parcelado (R$)",
            "Dívida Total (R$)",
            "Peso na Dívida (%)",
            "Teto Mensal Rateado (R$)"
        ]].sort_values(by="Dívida Total (R$)", ascending=False)

        st.subheader("📈 Concentração da Dívida por Instituição Financeira")
        col_graf_cred, col_pct_cred = st.columns([2, 1])

        with col_graf_cred:
            df_cred_chart = df_exibicao_rateio[["Banco / Credor", "Dívida Total (R$)"]].set_index("Banco / Credor")
            st.bar_chart(df_cred_chart, color="#d9534f")

        with col_pct_cred:
            st.markdown("**Peso Percentual no Passivo Total**")
            for _, row in df_exibicao_rateio.iterrows():
                peso = row["Peso na Dívida (%)"]
                st.write(f"**{row['Banco / Credor']}:** {peso:.1f}% (R$ {row['Dívida Total (R$)']:,.2f})")
                st.progress(min(1.0, peso / 100.0))

        if capacidade_pagamento <= 0:
            st.error(
                "🚨 **ALERTA DE SUPERENDIVIDAMENTO CRÍTICO:** Suas despesas essenciais consomem 100% da sua renda líquida. "
                "**NÃO pague nenhum credor** retirando recursos da alimentação, saúde ou moradia."
            )
            st.markdown("""
            **Conduta Recomendada (Lei nº 14.181/2021):**
            1. **Preservação Integral do Mínimo Existencial:** Suspenda pagamentos de crédito não garantido até recompor sua margem financeira.
            2. **Repactuação Global Judicial/Procon:** Apresente este quadro consolidado requerendo carência inicial de até 180 dias para início do plano.
            """)
        else:
            st.subheader("📊 Tabela de Distribuição Justa da Capacidade Real de Pagamento (CRP)")
            st.write(
                f"Sua margem mensal segura de **R$ {capacidade_pagamento:,.2f}** foi rateada proporcionalmente "
                "entre todos os credores (cartões + empréstimos):"
            )

            st.dataframe(
                df_exibicao_rateio.style.format({
                    "Saldo Vencido / Atual (R$)": "R$ {:,.2f}",
                    "Saldo Vincendo / Parcelado (R$)": "R$ {:,.2f}",
                    "Dívida Total (R$)": "R$ {:,.2f}",
                    "Peso na Dívida (%)": "{:.2f}%",
                    "Teto Mensal Rateado (R$)": "R$ {:,.2f}",
                }),
                use_container_width=True,
                hide_index=True
            )

            st.divider()
            tab1, tab2, tab3 = st.tabs([
                "Opção A: Plano Global Lei 14.181/2021 (Até 60x)",
                "Opção B: Acordo Parcelado Extrajudicial",
                "Opção C: Formação de Reserva & Quitação com Deságio"
            ])

            with tab1:
                st.subheader("Proposta de Repactuação Global (Rito do Superendividamento)")
                prazo_global = st.slider("Prazo do Plano Global (meses - teto legal de 60x)", 12, 60, 60, 6)
                juros_plano = st.slider("Correção/Juros remuneratórios propostos na audiência (% a.m.)", 0.0, 1.5, 0.5, 0.1)

                df_plano = df_exibicao_rateio.copy()
                df_plano["Parcela Proposta (R$)"] = df_plano["Dívida Total (R$)"].apply(
                    lambda d: calcular_parcela_price(d, juros_plano, prazo_global)
                )
                soma_parcelas_propostas = df_plano["Parcela Proposta (R$)"].sum()

                if soma_parcelas_propostas <= capacidade_pagamento:
                    st.success(
                        f"✅ **Plano Viável:** Em **{prazo_global} meses**, a soma das parcelas de todos os credores fica em "
                        f"**R$ {soma_parcelas_propostas:,.2f}/mês**, cabendo integralmente dentro da sua CRP de R$ {capacidade_pagamento:,.2f}."
                    )
                else:
                    st.warning(
                        f"⚠️ **Necessidade de Deságio no Principal:** Mesmo em {prazo_global}x, as parcelas somam "
                        f"**R$ {soma_parcelas_propostas:,.2f}/mês**, superando seu teto de **R$ {capacidade_pagamento:,.2f}**. "
                        "Na conciliação, a proposta deve travar o pagamento mensal no **Teto Mensal Rateado** de cada credor."
                    )

                st.dataframe(
                    df_plano[["Banco / Credor", "Modalidade", "Dívida Total (R$)", "Peso na Dívida (%)", "Teto Mensal Rateado (R$)", "Parcela Proposta (R$)"]].style.format({
                        "Dívida Total (R$)": "R$ {:,.2f}",
                        "Peso na Dívida (%)": "{:.2f}%",
                        "Teto Mensal Rateado (R$)": "R$ {:,.2f}",
                        "Parcela Proposta (R$)": "R$ {:,.2f}",
                    }),
                    use_container_width=True,
                    hide_index=True
                )

            with tab2:
                st.subheader("Simulação de Acordo Extrajudicial Individualizado")
                taxa_extrajudicial = st.slider("Taxa média oferecida pelos bancos para parcelamento (% a.m.)", 1.5, 8.0, 3.0, 0.1)

                prazo_encontrado = None
                for m in range(6, 49):
                    soma_m = sum(calcular_parcela_price(d, taxa_extrajudicial, m) for d in df_credores["Dívida Total (R$)"])
                    if soma_m <= capacidade_pagamento:
                        prazo_encontrado = (m, soma_m)
                        break

                if prazo_encontrado:
                    st.success(
                        f"Possível quitar todos os credores simultaneamente em **{prazo_encontrado[0]} parcelas**, "
                        f"totalizando **R$ {prazo_encontrado[1]:,.2f}/mês** (respeitando o teto rateado de cada instituição)."
                    )
                else:
                    st.error(
                        "A essa taxa de juros, nenhum prazo até 48 meses cabe na Capacidade Real de Pagamento sem cortar itens essenciais. "
                        "Recomenda-se a **Opção A (Conciliação Judicial/Procon)** ou a **Opção C (Reserva para Deságio)**."
                    )

            with tab3:
                st.subheader("Estratégia de Acúmulo de Reserva e Liquidação à Vista por Credor")
                desconto_meta = st.slider("Meta de desconto para quitação à vista (Haircut %)", 40, 85, 70, 5)

                df_desagio = df_exibicao_rateio[["Banco / Credor", "Modalidade", "Dívida Total (R$)", "Teto Mensal Rateado (R$)"]].copy()
                df_desagio["Alvo para Acordo à Vista (R$)"] = df_desagio["Dívida Total (R$)"] * (1 - desconto_meta / 100.0)
                df_desagio["Meses de Poupança (Pro-Rata)"] = (
                    df_desagio["Alvo para Acordo à Vista (R$)"] / df_desagio["Teto Mensal Rateado (R$)"]
                ).apply(lambda x: int(x) + 1 if x > 0 else 0)

                total_alvo_acordo = df_desagio["Alvo para Acordo à Vista (R$)"].sum()
                meses_totais_reserva = int(total_alvo_acordo / capacidade_pagamento) + 1

                st.info(
                    f"Poupando **R$ {capacidade_pagamento:,.2f}/mês** em aplicação de liquidez diária (100% CDI), "
                    f"você acumula **R$ {total_alvo_acordo:,.2f}** em aproximadamente **{meses_totais_reserva} meses** "
                    f"para liquidar **todos** os credores à vista com {desconto_meta}% de desconto."
                )

                st.dataframe(
                    df_desagio.style.format({
                        "Dívida Total (R$)": "R$ {:,.2f}",
                        "Teto Mensal Rateado (R$)": "R$ {:,.2f}",
                        "Alvo para Acordo à Vista (R$)": "R$ {:,.2f}",
                        "Meses de Poupança (Pro-Rata)": "{} meses"
                    }),
                    use_container_width=True,
                    hide_index=True
                )

# ================= SEÇÃO 4: PLANEJAMENTO FINANCEIRO SAUDÁVEL (CIENTÍFICO) =================
st.divider()
st.header("4. Prevenção de Reincidência & Planejamento Financeiro Saudável")
st.markdown(
    "Gere um plano comportamental personalizado (baseado em **Economia Comportamental** e **diretrizes BCB/OCDE**) "
    "para blindar o orçamento e impedir o novo acúmulo de dívidas."
)

if st.button("🧠 Gerar Proposta de Planejamento Financeiro Saudável", type="primary"):
    plano_texto = gerar_planejamento_saudavel_texto(
        renda=renda_liquida,
        custo_essencial=custo_protegido,
        reserva_dia_a_dia=reserva_dia_a_dia,
        crp=capacidade_pagamento,
        passivo_total=passivo_global
    )

    teto_semanal = reserva_dia_a_dia / 4.33 if reserva_dia_a_dia > 0 else 0.0
    reserva_3m = custo_protegido * 3
    reserva_6m = custo_protegido * 6

    c1, c2, c3 = st.columns(3)
    c1.metric("Teto Semanal para o Dia a Dia", f"R$ {teto_semanal:,.2f}/semana", help="Regra da Contabilidade Mental: dividir o gasto variável por semana evita o estouro antes do dia 20.")
    c2.metric("Meta Reserva de Emergência (Mínima)", f"R$ {reserva_3m:,.2f}", help="Equivalente a 3 meses do custo de subsistência protegido (padrão OCDE/BCB).")
    c3.metric("Meta Reserva Ideal (Blindagem Total)", f"R$ {reserva_6m:,.2f}", help="Equivalente a 6 meses do custo de subsistência protegido.")

    st.success("Protocolo comportamental gerado com sucesso! Você pode visualizar o resumo abaixo ou baixar o documento completo.")

    with st.expander("📋 Visualizar Protocolo Completo de Saúde Financeira", expanded=True):
        st.code(plano_texto, language="text")

    st.download_button(
        label="📥 Baixar Plano de Planejamento Financeiro (.txt)",
        data=plano_texto.encode("utf-8"),
        file_name=f"Planejamento_Financeiro_Saudavel_{datetime.now().strftime('%Y%m%d')}.txt",
        mime="text/plain"
    )

if auditoria_textos:
    with st.expander("🔍 Auditoria: Ver texto bruto extraído das faturas"):
        arquivo_selecionado = st.selectbox("Escolha o arquivo para inspecionar:", list(auditoria_textos.keys()))
        if arquivo_selecionado:
            st.text(auditoria_textos[arquivo_selecionado][:4000])
