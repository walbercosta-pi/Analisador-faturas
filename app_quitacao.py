import streamlit as st
import pandas as pd
import pdfplumber
import pytesseract
from pdf2image import convert_from_bytes
from PIL import Image, ImageOps, ImageEnhance
import re
import io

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


# ================= INTERFACE DO USUÁRIO =================
st.title("💳 Diagnóstico Multicredores & Rateio Proporcional de Dívidas")
st.markdown(
    "Consolidação de múltiplas faturas bancárias com **OCR híbrido**, **blindagem do mínimo existencial** "
    "e **rateio proporcional (pro-rata)** conforme a Lei nº 14.181/2021."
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

    total_essencial = moradia + alimentacao + contas_basicas + saude_transporte + reserva_dia_a_dia
    custo_protegido = max(total_essencial, MINIMO_EXISTENCIAL_LEGAL)
    capacidade_pagamento = max(0.0, renda_liquida - custo_protegido)

    st.divider()
    st.metric("Custo de Subsistência Protegido", f"R$ {custo_protegido:,.2f}")
    st.metric(
        "Capacidade Real de Pagamento (CRP)",
        f"R$ {capacidade_pagamento:,.2f}/mês",
        delta=f"{(capacidade_pagamento/renda_liquida*100):.1f}% da renda" if renda_liquida > 0 else "0%"
    )

# Área Principal: Upload Múltiplo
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
        st.success(f"**{len(registros_faturas)} fatura(s)** carregada(s). Confira ou edite os valores na tabela abaixo antes do rateio:")

        st.subheader("3. Quadro Consolidado de Credores (Editável)")
        df_base = pd.DataFrame(registros_faturas)

        # Tabela interativa para ajuste manual de valores ou nomes de bancos
        df_editado = st.data_editor(
            df_base,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Banco / Credor": st.column_config.TextColumn("Banco / Credor", required=True),
                "Arquivo": st.column_config.TextColumn("Arquivo", disabled=True),
                "Leitura": st.column_config.TextColumn("Método", disabled=True),
                "Fatura Atual (R$)": st.column_config.NumberColumn("Fatura Atual (R$)", min_value=0.0, step=50.0, format="R$ %.2f"),
                "Parcelas Futuras (R$)": st.column_config.NumberColumn("Parcelas Futuras (R$)", min_value=0.0, step=50.0, format="R$ %.2f"),
                "Juros Rotativo (% a.m.)": st.column_config.NumberColumn("Rotativo (% a.m.)", min_value=0.0, step=0.5, format="%.2f%%"),
            }
        )

        # Agrupa por banco caso o usuário suba duas faturas ou cartões diferentes do mesmo banco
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

        # Cálculo do Rateio Proporcional (Pro-Rata)
        if passivo_global > 0:
            df_credores["Peso na Dívida (%)"] = (df_credores["Dívida Total (R$)"] / passivo_global) * 100.0
            df_credores["Teto Mensal Rateado (R$)"] = (df_credores["Dívida Total (R$)"] / passivo_global) * capacidade_pagamento
        else:
            df_credores["Peso na Dívida (%)"] = 0.0
            df_credores["Teto Mensal Rateado (R$)"] = 0.0

        # Métricas Globais
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Credores Consolidados", f"{len(df_credores)} banco(s)")
        m2.metric("Soma das Faturas Atuais", f"R$ {total_faturas_atuais:,.2f}")
        m3.metric("Parcelas Futuras Totais", f"R$ {total_parcelado_futuro:,.2f}")
        m4.metric("Passivo Global Consolidado", f"R$ {passivo_global:,.2f}")

        st.divider()
        st.header("4. Plano de Rateio Proporcional entre Credores")

        if passivo_global <= 0:
            st.info("Nenhum saldo devedor identificado. Preencha os valores na tabela acima para calcular o rateio.")
        elif capacidade_pagamento <= 0:
            st.error(
                "🚨 **ALERTA DE SUPERENDIVIDAMENTO CRÍTICO:** Suas despesas essenciais consomem 100% da sua renda líquida. "
                "**NÃO pague nenhum cartão** retirando recursos da alimentação, saúde ou moradia."
            )
            st.markdown("""
            **Conduta Recomendada (Lei nº 14.181/2021):**
            1. **Preservação Integral do Mínimo Existencial:** Suspenda pagamentos de crédito não garantido até recompor sua margem financeira.
            2. **Repactuação Global Judicial/Procon:** Apresente este quadro consolidado de credores requerendo carência inicial de até 180 dias para início do plano de pagamento.
            """)
        else:
            # Tabela Principal de Rateio Pro-Rata
            st.subheader("📊 Distribuição Justa da Capacidade Real de Pagamento (CRP)")
            st.write(
                f"Sua margem mensal segura de **R$ {capacidade_pagamento:,.2f}** foi rateada exatamente na proporção "
                "do saldo devedor de cada instituição financeira:"
            )

            df_exibicao_rateio = df_credores[[
                "Banco / Credor",
                "Fatura Atual (R$)",
                "Parcelas Futuras (R$)",
                "Dívida Total (R$)",
                "Peso na Dívida (%)",
                "Teto Mensal Rateado (R$)"
            ]].sort_values(by="Dívida Total (R$)", ascending=False)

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
            tab1, tab2, tab3 = st.tabs([
                "Opção A: Plano Global Lei 14.181/2021 (Até 60x)",
                "Opção B: Acordo Parcelado por Credor",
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
                        f"✅ **Plano Viável:** Em **{prazo_global} meses**, a soma das parcelas de todos os bancos fica em "
                        f"**R$ {soma_parcelas_propostas:,.2f}/mês**, cabendo integralmente dentro da sua CRP de R$ {capacidade_pagamento:,.2f}."
                    )
                else:
                    st.warning(
                        f"⚠️ **Necessidade de Deságio no Principal:** Mesmo em {prazo_global}x, as parcelas somam "
                        f"**R$ {soma_parcelas_propostas:,.2f}/mês**, superando seu teto de **R$ {capacidade_pagamento:,.2f}**. "
                        "Na audiência de conciliação, a proposta deverá travar o pagamento mensal no **Teto Mensal Rateado** de cada credor."
                    )

                st.dataframe(
                    df_plano[["Banco / Credor", "Dívida Total (R$)", "Peso na Dívida (%)", "Teto Mensal Rateado (R$)", "Parcela Proposta (R$)"]].style.format({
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
                        f"totalizando **R$ {prazo_encontrado[1]:,.2f}/mês** (respeitando o teto rateado de cada banco)."
                    )
                else:
                    st.error(
                        "A essa taxa de juros, nenhum prazo até 48 meses cabe na Capacidade Real de Pagamento sem cortar itens essenciais. "
                        "Recomenda-se a **Opção A (Conciliação Judicial/Procon)** ou a **Opção C (Reserva para Deságio)**."
                    )

            with tab3:
                st.subheader("Estratégia de Acúmulo de Reserva e Liquidação à Vista por Credor")
                desconto_meta = st.slider("Meta de desconto para quitação à vista (Haircut %)", 40, 85, 70, 5)

                df_desagio = df_exibicao_rateio[["Banco / Credor", "Dívida Total (R$)", "Teto Mensal Rateado (R$)"]].copy()
                df_desagio["Alvo para Acordo à Vista (R$)"] = df_desagio["Dívida Total (R$)"] * (1 - desconto_meta / 100.0)
                df_desagio["Meses de Poupança (Pro-Rata)"] = (
                    df_desagio["Alvo para Acordo à Vista (R$)"] / df_desagio["Teto Mensal Rateado (R$)"]
                ).apply(lambda x: int(x) + 1 if x > 0 else 0)

                total_alvo_acordo = df_desagio["Alvo para Acordo à Vista (R$)"].sum()
                meses_totais_reserva = int(total_alvo_acordo / capacidade_pagamento) + 1

                st.info(
                    f"Poupando **R$ {capacidade_pagamento:,.2f}/mês** em aplicação de liquidez diária (100% CDI), "
                    f"você acumula **R$ {total_alvo_acordo:,.2f}** em aproximadamente **{meses_totais_reserva} meses** "
                    f"para liquidar **todos** os bancos à vista com {desconto_meta}% de desconto."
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

        with st.expander("🔍 Auditoria: Ver texto bruto extraído de cada arquivo"):
            arquivo_selecionado = st.selectbox("Escolha o arquivo para inspecionar:", list(auditoria_textos.keys()))
            if arquivo_selecionado:
                st.text(auditoria_textos[arquivo_selecionado][:4000])
