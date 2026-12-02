import streamlit as st
import pandas as pd
import pdfplumber
import pytesseract
from pdf2image import convert_from_bytes
from PIL import Image, ImageOps, ImageEnhance
from datetime import datetime
import re
import io

st.set_page_config(
    page_title="Analisador Multicredores & Rito Lei 14.181/2021",
    page_icon="⚖️",
    layout="wide"
)

MINIMO_EXISTENCIAL_LEGAL = 600.00


def detectar_banco(texto: str, nome_arquivo: str) -> str:
    base_busca = (texto[:2500] + " " + nome_arquivo).lower()
    bancos = [
        ("Nubank (Nu Pagamentos S.A.)", r"nubank|nu\s*pagamentos"),
        ("Itaú Unibanco S.A.", r"ita[uú]|itaucard|personnalit[eé]"),
        ("Banco Bradesco S.A.", r"bradesco|bradescard"),
        ("Banco do Brasil S.A.", r"banco\s+do\s+brasil|ourocard|\bbb\b"),
        ("Banco Santander (Brasil) S.A.", r"santander|way\s+santander"),
        ("Caixa Econômica Federal", r"caixa\s+econ[oô]mica|\bcaixa\b|elo\s+caixa"),
        ("Banco Inter S.A.", r"banco\s+inter|\binter\b"),
        ("Banco C6 S.A.", r"c6\s*bank|\bc6\b"),
        ("Banco BTG Pactual S.A.", r"btg\s*pactual|\bbtg\b"),
        ("PicPay Instituição de Pagamento S.A.", r"picpay"),
        ("Mercado Pago Instituição de Pagamento Ltda.", r"mercado\s+pago|mercado\s+livre"),
        ("Banco XP S.A.", r"banco\s+xp|cart[aã]o\s+xp"),
        ("Sicredi", r"sicredi"),
        ("Sicoob", r"sicoob"),
    ]
    for nome_banco, padrao in bancos:
        if re.search(padrao, base_busca):
            return nome_banco
    return f"Credor ({nome_arquivo[:18]})"


def preprocessar_imagem_ocr(imagem: Image.Image) -> Image.Image:
    img_cinza = ImageOps.grayscale(imagem)
    enhancer = ImageEnhance.Contrast(img_cinza)
    return enhancer.enhance(2.0)


def executar_ocr_pdf(arquivo_bytes: bytes, nome_arquivo: str) -> str:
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
    img = Image.open(io.BytesIO(arquivo_bytes))
    img_tratada = preprocessar_imagem_ocr(img)
    texto_ocr = pytesseract.image_to_string(img_tratada, lang="por", config="--psm 6")
    return interpretar_texto_fatura(texto_ocr, "OCR (Imagem/Print)", nome_arquivo)


def extrair_dados_csv(arquivo_bytes: bytes, nome_arquivo: str) -> dict:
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
    if principal <= 0:
        return 0.0
    if taxa_mensal_pct == 0:
        return principal / meses
    i = taxa_mensal_pct / 100.0
    return principal * (i * (1 + i)**meses) / ((1 + i)**meses - 1)


def obter_aliquota_ir(meses: int) -> float:
    """Retorna a alíquota da tabela regressiva de IR para Renda Fixa conforme o prazo em meses."""
    dias = meses * 30
    if dias <= 180:
        return 0.225
    elif dias <= 360:
        return 0.200
    elif dias <= 720:
        return 0.175
    else:
        return 0.150


def simular_acumulo_investimento(aporte_mensal: float, taxa_anual_pct: float, meses: int, isento_ir: bool = False) -> dict:
    """Calcula saldo acumulado, juros brutos, IR descontado e saldo líquido final."""
    if aporte_mensal <= 0 or meses <= 0:
        return {"total_aportado": 0.0, "juros_liquidos": 0.0, "saldo_liquido": 0.0, "taxa_mensal_liq": 0.0}

    taxa_mensal_bruta = (1 + taxa_anual_pct / 100.0)**(1 / 12.0) - 1.0
    if taxa_mensal_bruta > 0:
        saldo_bruto = aporte_mensal * (((1 + taxa_mensal_bruta)**meses - 1) / taxa_mensal_bruta)
    else:
        saldo_bruto = aporte_mensal * meses

    total_aportado = aporte_mensal * meses
    rendimento_bruto = max(0.0, saldo_bruto - total_aportado)

    aliquota_ir = 0.0 if isento_ir else obter_aliquota_ir(meses)
    imposto = rendimento_bruto * aliquota_ir
    juros_liquidos = rendimento_bruto - imposto
    saldo_liquido = total_aportado + juros_liquidos
    taxa_mensal_liq = taxa_mensal_bruta * (1 - aliquota_ir) * 100.0

    return {
        "total_aportado": total_aportado,
        "juros_liquidos": juros_liquidos,
        "saldo_liquido": saldo_liquido,
        "taxa_mensal_liq": taxa_mensal_liq,
        "aliquota_ir_pct": aliquota_ir * 100.0
    }


def calcular_meses_para_meta(aporte_mensal: float, meta_valor: float, taxa_anual_pct: float, isento_ir: bool = False) -> int:
    """Encontra exatamente em quantos meses o saldo líquido atinge a meta de quitação."""
    if aporte_mensal <= 0 or meta_valor <= 0:
        return 0
    for m in range(1, 121):
        res = simular_acumulo_investimento(aporte_mensal, taxa_anual_pct, m, isento_ir)
        if res["saldo_liquido"] >= meta_valor:
            return m
    return 120


def formatar_moeda_br(valor: float) -> str:
    if pd.isna(valor):
        valor = 0.0
    return f"R$ {valor:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def gerar_minuta_peticao(
    comarca: str,
    nome_autor: str,
    qualificacao_autor: str,
    renda_liquida: float,
    despesas_dict: dict,
    custo_protegido: float,
    capacidade_pagamento: float,
    df_rateio: pd.DataFrame,
    passivo_global: float,
    prazo_meses: int,
    carencia_dias: int
) -> str:
    lista_reus = "\n".join([f"   - {row['Banco / Credor']}" for _, row in df_rateio.iterrows()])
    
    linhas_tabela_credores = ""
    for _, row in df_rateio.iterrows():
        peso = 0.0 if pd.isna(row['Peso na Dívida (%)']) else row['Peso na Dívida (%)']
        teto = 0.0 if pd.isna(row['Teto Mensal Rateado (R$)']) else row['Teto Mensal Rateado (R$)']
        linhas_tabela_credores += (
            f"   * {row['Banco / Credor']}: Passivo de {formatar_moeda_br(row['Dívida Total (R$)'])} "
            f"({peso:.2f}% do total) -> Parcela Mensal Proposta: "
            f"{formatar_moeda_br(teto)}\n"
        )

    data_hoje = datetime.now().strftime("%d/%m/%Y")

    minuta = f"""EXCELENTÍSSIMO(A) SENHOR(A) DOUTOR(A) JUIZ(A) DE DIREITO DA ___ VARA CÍVEL / JUIZADO ESPECIAL CÍVEL DA COMARCA DE {comarca.upper()}

PRIORIDADE DE TRAMITAÇÃO — RITO ESPECIAL DO SUPERENDIVIDAMENTO (LEI Nº 14.181/2021)
PEDIDO DE TUTELA DE URGÊNCIA DE NATUREZA ANTECIPADA

{nome_autor.upper()}, {qualificacao_autor}, vem, respeitosamente, à presença de Vossa Excelência, por seu(sua) advogado(a) infra-assinado(a), propor a presente

AÇÃO DE REPACTUAÇÃO DE DÍVIDAS POR SUPERENDIVIDAMENTO
(Com fundamento nos arts. 54-A, 104-A e 104-B do Código de Defesa do Consumidor — Lei nº 14.181/2021)

em face das seguintes instituições financeiras credoras (litisconsórcio passivo necessário para concurso universal de credores):
{lista_reus}

pelos fatos e fundamentos jurídicos a seguir expostos:

1. DA GRATUIDADE DA JUSTIÇA
O(A) Requerente encontra-se em situação de manifesta hipossuficiência econômico-financeira, justamente em razão do comprometimento de sua renda líquida com obrigações creditícias que ameaçam sua subsistência básica, não dispondo de recursos para arcar com custas processuais e honorários advocatícios sem prejuízo do próprio sustento e de sua família, requerendo os benefícios da Gratuidade da Justiça, nos termos do art. 98 do CPC.

2. SÍNTESE FÁTICA E DEMONSTRAÇÃO DA IMPOSSIBILIDADE DE PAGAMENTO SEM PREJUÍZO DO MÍNIMO EXISTENCIAL
O(A) Requerente aufere renda líquida mensal de {formatar_moeda_br(renda_liquida)}. Contudo, em decorrência da concessão de crédito rotativo e parcelamentos em cartões de crédito com encargos remuneratórios e moratórios exponenciais, viu seu passivo consumerista atingir o montante consolidado de {formatar_moeda_br(passivo_global)}.

Conforme documentação anexa (extratos bancários, faturas e comprovantes de despesas básicas), o orçamento estritamente necessário à preservação do mínimo existencial do(a) Requerente e de seu núcleo familiar totaliza {formatar_moeda_br(custo_protegido)} mensais, assim discriminado:
   - Moradia (Aluguel/Condomínio/IPTU): {formatar_moeda_br(despesas_dict['moradia'])}
   - Alimentação básica e higiene: {formatar_moeda_br(despesas_dict['alimentacao'])}
   - Serviços essenciais (Água, Energia, Gás, Internet): {formatar_moeda_br(despesas_dict['contas_basicas'])}
   - Saúde, medicamentos e transporte: {formatar_moeda_br(despesas_dict['saude_transporte'])}
   - Reserva mínima para subsistência diária e imprevistos: {formatar_moeda_br(despesas_dict['reserva_dia_a_dia'])}

Deduzido o custo de subsistência protegido ({formatar_moeda_br(custo_protegido)}) da renda líquida mensal ({formatar_moeda_br(renda_liquida)}), apura-se uma Capacidade Real de Pagamento (CRP) de {formatar_moeda_br(capacidade_pagamento)} por mês — único valor passível de destinação aos credores sem violação à dignidade da pessoa humana (art. 1º, III, da CF/88 e Decreto nº 11.567/2023).

3. DO DIREITO E DO PLANO GLOBAL DE PAGAMENTO (ARTS. 104-A E 104-B DO CDC)
A Lei nº 14.181/2021 positivou no ordenamento jurídico brasileiro o dever de prevenção e tratamento do superendividamento do consumidor pessoa natural de boa-fé (art. 54-A, § 1º, do CDC), assegurando a instauração de processo de repactuação de dívidas mediante plano de pagamento com prazo máximo de 5 (cinco) anos (60 meses), preservado o mínimo existencial.

Em estrita observância ao princípio da igualdade entre os credores (par conditio creditorum), o(a) Requerente apresenta proposta de plano global de pagamento em {prazo_meses} parcelas mensais, com carência inicial de {carencia_dias} dias para o vencimento da primeira parcela (art. 104-A, § 4º, II, do CDC), distribuindo sua Capacidade Real de Pagamento ({formatar_moeda_br(capacidade_pagamento)}/mês) de forma estritamente proporcional ao crédito de cada instituição:

{linhas_tabela_credores}

4. DA TUTELA DE URGÊNCIA (ART. 300 DO CPC C/C ART. 104-A DO CDC)
Estão presentes a probabilidade do direito (demonstrada pelas faturas anexas e pela incidência direta da Lei nº 14.181/2021) e o perigo de dano irreparável ou de difícil reparação, uma vez que a manutenção de débitos automáticos em conta corrente, bloqueios de limite e encargos de mora inviabiliza a alimentação e moradia do(a) Requerente durante o trâmite processual.

5. DOS PEDIDOS
Diante do exposto, requer a Vossa Excelência:
a) A concessão dos benefícios da Gratuidade da Justiça (art. 98 do CPC);
b) O deferimento da Tutela de Urgência para determinar que os Requeridos se abstenham de efetuar descontos em conta corrente/salário referentes às faturas objeto desta ação, suspendendo-se a exigibilidade das parcelas e encargos moratórios até a realização da audiência conciliatória;
c) A designação de audiência de conciliação global, com a citação/intimação de todos os credores para comparecimento pessoal ou por procurador com poderes especiais para transigir, sob pena de aplicação das sanções previstas no art. 104-A, § 2º, do CDC (suspensão da exigibilidade do débito, interrupção dos encargos da mora e sujeição compulsória ao plano);
d) Frustrada a conciliação em relação a quaisquer credores, a instauração do processo por superendividamento para revisão e integração dos contratos e repactuação compulsória das dívidas remanescentes (art. 104-B do CDC), homologando-se o plano de pagamento em {prazo_meses} meses, com carência de {carencia_dias} dias e teto mensal global de {formatar_moeda_br(capacidade_pagamento)}, rateado proporcionalmente conforme demonstrado;
e) A produção de todas as provas em direito admitidas, especialmente documental e pericial contábil, caso necessária.

Dá-se à causa o valor de {formatar_moeda_br(passivo_global)}.

Termos em que,
Pede deferimento.

{comarca}, {data_hoje}.

____________________________________________________
Advogado(a) — OAB/__ nº ______
"""
    return minuta


# ================= INTERFACE DO USUÁRIO =================
st.title("⚖️ Diagnóstico Multicredores & Rito da Lei do Superendividamento")
st.markdown(
    "Consolidação de faturas com **OCR híbrido**, **blindagem do mínimo existencial**, **rateio proporcional (pro-rata)** "
    "e **roteiro prático + minuta inicial (Lei nº 14.181/2021)**."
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

    despesas_dict = {
        "moradia": moradia,
        "alimentacao": alimentacao,
        "contas_basicas": contas_basicas,
        "saude_transporte": saude_transporte,
        "reserva_dia_a_dia": reserva_dia_a_dia,
    }

    total_essencial = sum(despesas_dict.values())
    custo_protegido = max(total_essencial, MINIMO_EXISTENCIAL_LEGAL)
    capacidade_pagamento = max(0.0, renda_liquida - custo_protegido)

    st.divider()
    st.metric("Custo de Subsistência Protegido", formatar_moeda_br(custo_protegido))
    st.metric(
        "Capacidade Real de Pagamento (CRP)",
        f"{formatar_moeda_br(capacidade_pagamento)}/mês",
        delta=f"{(capacidade_pagamento/renda_liquida*100):.1f}% da renda" if renda_liquida > 0 else "0%"
    )

st.header("2. Upload das Faturas (Múltiplos Bancos)")
col_up, col_opt = st.columns([3, 1])
with col_up:
    arquivos = st.file_uploader(
        "Selecione uma ou várias faturas simultaneamente (PDF nativo, PDF escaneado, Print PNG/JPG ou CSV)",
        type=["pdf", "csv", "png", "jpg", "jpeg"],
        accept_multiple_files=True
    )
with col_opt:
    st.write("")
    st.write("")
    forcar_ocr = st.checkbox("Forçar leitura via OCR", help="Marque se algum PDF tiver fontes ilegíveis na extração padrão.")

if arquivos:
    registros_faturas = []
    auditoria_textos = {}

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
                "Arquivo": dados["arquivo"],
                "Leitura": dados["metodo_extracao"],
                "Fatura Atual (R$)": float(dados["valor_total"]),
                "Parcelas Futuras (R$)": float(dados["saldo_parcelado_futuro"]),
                "Juros Rotativo (% a.m.)": float(dados["taxa_juros_mensal"]),
            })
            auditoria_textos[arq.name] = dados["texto_bruto"]
        except Exception as e:
            st.error(f"Erro ao ler **{arq.name}**: {e}")

    if registros_faturas:
        st.success(f"**{len(registros_faturas)} fatura(s)** carregada(s). Confira ou edite os valores na tabela abaixo:")

        st.subheader("3. Quadro Consolidado de Credores (Editável)")
        df_base = pd.DataFrame(registros_faturas)

        df_editado = st.data_editor(
            df_base,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Banco / Credor": st.column_config.TextColumn("Banco / Credor", required=True),
                "Arquivo": st.column_config.TextColumn("Arquivo", disabled=True),
                "Leitura": st.column_config.TextColumn("Método", disabled=True),
                "Fatura Atual (R$)": st.column_config.NumberColumn(
                    "Fatura Atual (R$)", min_value=0.0, step=50.0, format="R$ %.2f"
                ),
                "Parcelas Futuras (R$)": st.column_config.NumberColumn(
                    "Parcelas Futuras (R$)", min_value=0.0, step=50.0, format="R$ %.2f"
                ),
                "Juros Rotativo (% a.m.)": st.column_config.NumberColumn(
                    "Rotativo (% a.m.)", min_value=0.0, step=0.5, format="%.2f%%"
                ),
            }
        )

        df_credores = (
            df_editado
            .groupby("Banco / Credor", as_index=False)
            .agg({
                "Fatura Atual (R$)": "sum",
                "Parcelas Futuras (R$)": "sum",
                "Juros Rotativo (% a.m.)": "mean"
            })
        )
        df_credores["Dívida Total (R$)"] = df_credores["Fatura Atual (R$)"] + df_credores["Parcelas Futuras (R$)"]

        total_faturas_atuais = df_credores["Fatura Atual (R$)"].sum()
        total_parcelado_futuro = df_credores["Parcelas Futuras (R$)"].sum()
        passivo_global = df_credores["Dívida Total (R$)"].sum()

        if passivo_global > 0:
            df_credores["Peso na Dívida (%)"] = (df_credores["Dívida Total (R$)"] / passivo_global) * 100.0
            df_credores["Teto Mensal Rateado (R$)"] = (
                (df_credores["Dívida Total (R$)"] / passivo_global) * capacidade_pagamento
            )
        else:
            df_credores["Peso na Dívida (%)"] = 0.0
            df_credores["Teto Mensal Rateado (R$)"] = 0.0

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Credores Consolidados", f"{len(df_credores)} banco(s)")
        m2.metric("Soma das Faturas Atuais", formatar_moeda_br(total_faturas_atuais))
        m3.metric("Parcelas Futuras Totais", formatar_moeda_br(total_parcelado_futuro))
        m4.metric("Passivo Global Consolidado", formatar_moeda_br(passivo_global))

        st.divider()
        st.header("4. Plano de Rateio & Rito Jurídico-Administrativo")

        colunas_rateio = [
            "Banco / Credor",
            "Fatura Atual (R$)",
            "Parcelas Futuras (R$)",
            "Dívida Total (R$)",
            "Peso na Dívida (%)",
            "Teto Mensal Rateado (R$)"
        ]
        df_exibicao_rateio = df_credores[colunas_rateio].sort_values(by="Dívida Total (R$)", ascending=False).fillna(0.0)

        st.dataframe(
            df_exibicao_rateio.style.format({
                "Fatura Atual (R$)": "R$ {:,.2f}",
                "Parcelas Futuras (R$)": "R$ {:,.2f}",
                "Dívida Total (R$)": "R$ {:,.2f}",
                "Peso na Dívida (%)": "{:.2f}%",
                "Teto Mensal Rateado (R$)": "R$ {:,.2f}",
            }),
            use_container_width=True,
            hide_index=True
        )

        st.divider()
        tab1, tab2, tab3, tab4 = st.tabs([
            "Opção A: Plano Global (Até 60x)",
            "Opção B: Acordo Extrajudicial",
            "💰 Opção C: Reserva, Investimentos & Deságio",
            "⚖️ Opção D: Rito Lei 14.181/2021, Procon & Petição"
        ])

        with tab1:
            st.subheader("Simulação Matemática do Plano Global (Art. 104-A do CDC)")
            if capacidade_pagamento <= 0:
                st.error("🚨 Capacidade Real de Pagamento zerada. Utilize a Opção D para requerer carência inicial de 180 dias.")
            else:
                prazo_global = st.slider("Prazo do Plano Global (meses - teto legal de 60x)", 12, 60, 60, 6)
                juros_plano = st.slider("Correção/Juros remuneratórios propostos (% a.m.)", 0.0, 1.5, 0.5, 0.1)

                df_plano = df_exibicao_rateio.copy()
                df_plano["Parcela Proposta (R$)"] = df_plano["Dívida Total (R$)"].apply(
                    lambda d: calcular_parcela_price(d, juros_plano, prazo_global)
                )
                soma_parcelas_propostas = df_plano["Parcela Proposta (R$)"].sum()

                if soma_parcelas_propostas <= capacidade_pagamento:
                    st.success(
                        f"✅ **Plano Viável:** Soma das parcelas em {prazo_global}x = "
                        f"**{formatar_moeda_br(soma_parcelas_propostas)}/mês** (dentro da CRP)."
                    )
                else:
                    st.warning(
                        f"⚠️ **Necessidade de Deságio no Principal:** Em {prazo_global}x, as parcelas somam "
                        f"**{formatar_moeda_br(soma_parcelas_propostas)}/mês**, superando a CRP de "
                        f"**{formatar_moeda_br(capacidade_pagamento)}**. Na audiência, trava-se no Teto Mensal Rateado."
                    )

                colunas_plano = [
                    "Banco / Credor",
                    "Dívida Total (R$)",
                    "Peso na Dívida (%)",
                    "Teto Mensal Rateado (R$)",
                    "Parcela Proposta (R$)"
                ]
                st.dataframe(
                    df_plano[colunas_plano].style.format({
                        "Dívida Total (R$)": "R$ {:,.2f}",
                        "Peso na Dívida (%)": "{:.2f}%",
                        "Teto Mensal Rateado (R$)": "R$ {:,.2f}",
                        "Parcela Proposta (R$)": "R$ {:,.2f}",
                    }),
                    use_container_width=True,
                    hide_index=True
                )

        with tab2:
            st.subheader("Simulação de Acordo Parcelado Direto com os Bancos")
            if capacidade_pagamento <= 0:
                st.error("Sem margem mensal disponível para parcelamento imediato.")
            else:
                taxa_extrajudicial = st.slider("Taxa média oferecida pelos bancos (% a.m.)", 1.5, 8.0, 3.0, 0.1)
                prazo_encontrado = None
                for m in range(6, 49):
                    soma_m = sum(
                        calcular_parcela_price(d, taxa_extrajudicial, m)
                        for d in df_credores["Dívida Total (R$)"]
                    )
                    if soma_m <= capacidade_pagamento:
                        prazo_encontrado = (m, soma_m)
                        break

                if prazo_encontrado:
                    st.success(
                        f"Viável em **{prazo_encontrado[0]} parcelas**, totalizando "
                        f"**{formatar_moeda_br(prazo_encontrado[1])}/mês**."
                    )
                else:
                    st.error("Nenhum prazo até 48 meses cabe na CRP a essa taxa. Recomenda-se o rito da Opção D.")

        with tab3:
            st.subheader("💰 Estratégia de Reserva Inteligente, Rendimentos Líquidos & Quitação à Vista")
            if capacidade_pagamento <= 0:
                st.error("Sem margem mensal disponível para formação de reserva no momento.")
            else:
                c_inv1, c_inv2 = st.columns(2)
                with c_inv1:
                    desconto_meta = st.slider(
                        "Meta de desconto para quitação à vista (Haircut %)", 40, 85, 70, 5, key="slider_desagio_c"
                    )
                with c_inv2:
                    taxa_selic_anual = st.slider(
                        "Taxa Selic / CDI Anual Estimada (% a.a.)", 8.0, 16.0, 12.25, 0.25, key="slider_selic_c"
                    )

                total_alvo_acordo = passivo_global * (1 - desconto_meta / 100.0)
                meses_sem_juros = int(total_alvo_acordo / capacidade_pagamento) + 1 if total_alvo_acordo > 0 else 0

                # Definição das 5 opções de investimento adequadas para reserva de quitação
                opcoes_investimento = [
                    {
                        "Modalidade": "1. CDB Promocional (105% CDI - Liquidez Diária)",
                        "Taxa Anual (%)": taxa_selic_anual * 1.05,
                        "Isento IR": False,
                        "Liquidez & Risco": "Resgate D+0 | FGC até R$ 250 mil (bancos médios sólidos)"
                    },
                    {
                        "Modalidade": "2. Tesouro Selic (LFT - Governo Federal)",
                        "Taxa Anual (%)": max(0.0, taxa_selic_anual - 0.10),
                        "Isento IR": False,
                        "Liquidez & Risco": "Resgate D+1 | Risco Soberano (mais seguro do país)"
                    },
                    {
                        "Modalidade": "3. CDB Bancão / Conta Remunerada (100% CDI)",
                        "Taxa Anual (%)": taxa_selic_anual * 1.00,
                        "Isento IR": False,
                        "Liquidez & Risco": "Resgate D+0 | FGC até R$ 250 mil (alta liquidez)"
                    },
                    {
                        "Modalidade": "4. LCI / LCA Pós-Fixada (90% CDI - Isenta de IR)",
                        "Taxa Anual (%)": taxa_selic_anual * 0.90,
                        "Isento IR": True,
                        "Liquidez & Risco": "Carência mínima (9 a 12 meses) | Isenta de IR + FGC"
                    },
                    {
                        "Modalidade": "5. Caderneta de Poupança (Referência / Baseline)",
                        "Taxa Anual (%)": 6.17 + 1.5,
                        "Isento IR": True,
                        "Liquidez & Risco": "Resgate D+0 | Perde apenas no aniversário mensal"
                    },
                ]

                linhas_sim_inv = []
                for op in opcoes_investimento:
                    meses_atingir = calcular_meses_para_meta(
                        capacidade_pagamento, total_alvo_acordo, op["Taxa Anual (%)"], op["Isento IR"]
                    )
                    sim_no_prazo = simular_acumulo_investimento(
                        capacidade_pagamento, op["Taxa Anual (%)"], meses_atingir, op["Isento IR"]
                    )
                    linhas_sim_inv.append({
                        "Opção de Investimento": op["Modalidade"],
                        "Rentab. Bruta (% a.a.)": op["Taxa Anual (%)"],
                        "Rend. Líquido (% a.m.)": sim_no_prazo["taxa_mensal_liq"],
                        "Prazo p/ Meta": f"{meses_atingir} meses" if meses_atingir < 120 else "+120 meses",
                        "Total Sai do Bolso": sim_no_prazo["total_aportado"],
                        "Juros Líquidos Ganhos": sim_no_prazo["juros_liquidos"],
                        "Saldo Final Líquido": sim_no_prazo["saldo_liquido"],
                        "Liquidez e Garantia": op["Liquidez & Risco"]
                    })

                df_investimentos = pd.DataFrame(linhas_sim_inv)
                melhor_opcao = df_investimentos.iloc[0]

                st.success(
                    f"🎯 **Meta Global de Quitação ({desconto_meta}% de deságio):** **{formatar_moeda_br(total_alvo_acordo)}** "
                    f"(economia de **{formatar_moeda_br(passivo_global - total_alvo_acordo)}** sobre a dívida total). "
                    f"Aportando **{formatar_moeda_br(capacidade_pagamento)}/mês** no **CDB 105% CDI** ou **Tesouro Selic**, "
                    f"você atinge o valor em **{melhor_opcao['Prazo p/ Meta']}** (contra {meses_sem_juros} meses sem investir), "
                    f"com **{formatar_moeda_br(melhor_opcao['Juros Líquidos Ganhos'])}** pagos pelos próprios juros!"
                )

                st.markdown("#### 📊 Comparativo de Rendimentos Líquidos (Já Descontado Imposto de Renda)")
                st.dataframe(
                    df_investimentos.style.format({
                        "Rentab. Bruta (% a.a.)": "{:.2f}%",
                        "Rend. Líquido (% a.m.)": "{:.2f}%",
                        "Total Sai do Bolso": "R$ {:,.2f}",
                        "Juros Líquidos Ganhos": "R$ {:,.2f}",
                        "Saldo Final Líquido": "R$ {:,.2f}",
                    }),
                    use_container_width=True,
                    hide_index=True
                )

                st.warning(
                    "🛡️ **Regra de Blindagem Patrimonial (Obrigatória):** Nunca acumule a reserva de quitação em conta corrente, "
                    "poupança ou CDB de um banco para o qual você esteja devendo — os contratos bancários autorizam o débito automático "
                    "e a compensação unilateral do saldo. Abra conta em **instituição financeira neutra** (sem dívidas) ou invista direto no **Tesouro Selic**."
                )

                st.markdown("#### 📋 Cronograma Individual por Credor (Rateio Pro-Rata)")
                colunas_desagio = ["Banco / Credor", "Dívida Total (R$)", "Teto Mensal Rateado (R$)"]
                df_desagio = df_exibicao_rateio[colunas_desagio].copy()
                df_desagio["Alvo para Acordo à Vista (R$)"] = (
                    df_desagio["Dívida Total (R$)"] * (1 - desconto_meta / 100.0)
                )
                df_desagio["Meses Estimados (c/ 100% CDI)"] = df_desagio.apply(
                    lambda r: calcular_meses_para_meta(
                        r["Teto Mensal Rateado (R$)"],
                        r["Alvo para Acordo à Vista (R$)"],
                        taxa_selic_anual,
                        False
                    ),
                    axis=1
                )

                st.dataframe(
                    df_desagio.style.format({
                        "Dívida Total (R$)": "R$ {:,.2f}",
                        "Teto Mensal Rateado (R$)": "R$ {:,.2f}",
                        "Alvo para Acordo à Vista (R$)": "R$ {:,.2f}",
                        "Meses Estimados (c/ 100% CDI)": "{} meses"
                    }),
                    use_container_width=True,
                    hide_index=True
                )

        with tab4:
            st.subheader("⚖️ Guia Prático: Rito Administrativo (Consumidor.gov / Procon) e Judicial (Art. 104-A CDC)")
            st.markdown(
                "Navegue pelas 3 etapas abaixo para extrair o **texto de reclamação administrativa**, "
                "o **checklist do Procon/CEJUSC** e a **Petição Inicial preenchida**:"
            )

            sub_etapa1, sub_etapa2, sub_etapa3 = st.tabs([
                "1️⃣ Etapa 1: Consumidor.gov.br & BACEN",
                "2️⃣ Etapa 2: Procon & CEJUSC (Art. 104-C)",
                "3️⃣ Etapa 3: Gerador de Petição Inicial (Art. 104-A)"
            ])

            with sub_etapa1:
                st.markdown("""
                Antes ou paralelamente ao pedido de audiência global, registre uma reclamação individual contra **cada banco** na plataforma **[consumidor.gov.br](https://www.consumidor.gov.br)** (e no **Registrato/BACEN**). Isso cria prova documental da **boa-fé do consumidor** e da recusa bancária.

                **Passo a passo no Consumidor.gov.br:**
                1. **Problema:** Selecione *"Dificuldade para renegociar / parcelar dívida"* ou *"Cobrança indevida / abusiva"*.
                2. **Anexos obrigatórios:** Anexe as faturas analisadas e o comprovante de renda.
                3. **Texto-padrão pronto para colar na reclamação (selecione o credor abaixo):**
                """)

                lista_credores_nomes = df_exibicao_rateio["Banco / Credor"].tolist()
                credor_selecionado = st.selectbox(
                    "Gerar texto de reclamação para o credor:",
                    lista_credores_nomes,
                    key="select_credor_consumidor_gov"
                )
                dados_credor = df_exibicao_rateio[df_exibicao_rateio["Banco / Credor"] == credor_selecionado].iloc[0]

                texto_consumidor_gov = f"""À Instituição Financeira {credor_selecionado},

Na qualidade de consumidor(a) pessoa natural de boa-fé, venho formalizar pedido de repactuação de débito com fundamento nos arts. 6º, III, 54-B e 104-A do Código de Defesa do Consumidor (Lei nº 14.181/2021 — Lei do Superendividamento).

1. INFORMAÇÃO E TRANSPARÊNCIA (Art. 54-B do CDC): Requeiro a apresentação da planilha detalhada de evolução da dívida, discriminando o valor principal original, taxas de juros remuneratórios aplicadas mês a mês, encargos moratórios e Custo Efetivo Total (CET).

2. PROPOSTA DE PAGAMENTO PRESERVANDO O MÍNIMO EXISTENCIAL: Minha renda líquida mensal é de {formatar_moeda_br(renda_liquida)}, sendo {formatar_moeda_br(custo_protegido)} comprometidos com despesas essenciais de subsistência (moradia, alimentação, saúde e serviços básicos), restando a Capacidade Real de Pagamento global de {formatar_moeda_br(capacidade_pagamento)}/mês para rateio entre todos os meus credores.

Considerando que o débito junto a esta instituição ({formatar_moeda_br(dados_credor['Dívida Total (R$)'])}) representa {dados_credor['Peso na Dívida (%)']:.2f}% do meu passivo total, apresento proposta formal de repactuação em até 60 parcelas mensais respeitando o teto proporcional de {formatar_moeda_br(dados_credor['Teto Mensal Rateado (R$)'])}/mês (ou quitação à vista mediante deságio compatível sobre o principal).

Aguardo contraproposta formal e a suspensão imediata de encargos moratórios abusivos."""

                st.text_area(
                    "Copie e cole no campo 'Descrição da Reclamação' do Consumidor.gov.br:",
                    value=texto_consumidor_gov,
                    height=280,
                    key=f"txt_consumidor_{credor_selecionado}"
                )

            with sub_etapa2:
                st.markdown(f"""
                Nos termos do **art. 104-C do CDC**, os órgãos públicos do Sistema Nacional de Defesa do Consumidor (**Procon**, **Defensoria Pública** e **CEJUSCs** dos Tribunais) têm competência para instaurar a **audiência conciliatória global** reunindo todos os credores simultaneamente.

                **Checklist de Documentos para Protocolo no Procon / CEJUSC:**
                * **Documentos pessoais:** RG, CPF e comprovante de residência atualizado.
                * **Comprovantes de renda:** 3 últimos contracheques, extrato bancário ou declaração de imposto de renda/MEI.
                * **Comprovantes do Mínimo Existencial (Crucial):** Contas de água, luz, internet, contrato de aluguel/recibos, notas fiscais de supermercado e receitas/gastos médicos (comprovando o gasto de **{formatar_moeda_br(custo_protegido)}**).
                * **Relação de Credores e Contratos:** As faturas carregadas neste sistema e os protocolos de resposta do *Consumidor.gov.br*.
                * **Planilha de Rateio:** Imprima ou salve em PDF o quadro gerado na seção 4 desta ferramenta para anexar ao requerimento administrativo.
                """)

            with sub_etapa3:
                st.markdown("Preencha os dados processuais abaixo para gerar a minuta já alimentada com todos os cálculos das faturas:")
                
                c_p1, c_p2 = st.columns(2)
                with c_p1:
                    comarca_input = st.text_input("Comarca / Cidade-UF", value="Parnaíba - PI", key="pet_comarca")
                    nome_autor_input = st.text_input("Nome Completo do(a) Requerente", value="[NOME COMPLETO DO CONSUMIDOR]", key="pet_autor")
                with c_p2:
                    prazo_peticao = st.number_input("Prazo do Plano (meses - máx. 60)", min_value=12, max_value=60, value=60, step=6, key="pet_prazo")
                    carencia_peticao = st.number_input("Carência para 1ª parcela (dias - máx. 180)", min_value=30, max_value=180, value=180, step=30, key="pet_carencia")
                
                qualificacao_input = st.text_input(
                    "Qualificação completa (nacionalidade, estado civil, profissão, CPF, endereço)",
                    value="brasileiro(a), [estado civil], [profissão], inscrito(a) no CPF sob o nº [000.000.000-00], residente e domiciliado(a) na [Endereço Completo]",
                    key="pet_qualificacao"
                )

                texto_peticao = gerar_minuta_peticao(
                    comarca=comarca_input,
                    nome_autor=nome_autor_input,
                    qualificacao_autor=qualificacao_input,
                    renda_liquida=renda_liquida,
                    despesas_dict=despesas_dict,
                    custo_protegido=custo_protegido,
                    capacidade_pagamento=capacidade_pagamento,
                    df_rateio=df_exibicao_rateio,
                    passivo_global=passivo_global,
                    prazo_meses=prazo_peticao,
                    carencia_dias=carencia_peticao
                )

                st.text_area("Pré-visualização da Minuta da Petição Inicial:", value=texto_peticao, height=380, key="pet_preview")

                st.download_button(
                    label="📥 Baixar Minuta da Petição Inicial (.txt pronta para Word/Docs)",
                    data=texto_peticao.encode("utf-8"),
                    file_name=f"Peticao_Repactuacao_Lei14181_{datetime.now().strftime('%Y%m%d')}.txt",
                    mime="text/plain"
                )

        with st.expander("🔍 Auditoria: Ver texto bruto extraído de cada arquivo"):
            arquivo_selecionado = st.selectbox("Escolha o arquivo para inspecionar:", list(auditoria_textos.keys()))
            if arquivo_selecionado:
                st.text(auditoria_textos[arquivo_selecionado][:4000])
