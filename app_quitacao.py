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
    page_title="Analisador de Faturas & Saneamento de Dívidas",
    page_icon="💳",
    layout="wide"
)

# Piso legal de referência (Decreto 11.567/2023 - Mínimo Existencial)
MINIMO_EXISTENCIAL_LEGAL = 600.00


def preprocessar_imagem_ocr(imagem: Image.Image) -> Image.Image:
    """Melhora contraste e converte para escala de cinza para aumentar a precisão do OCR em números."""
    img_cinza = ImageOps.grayscale(imagem)
    enhancer = ImageEnhance.Contrast(img_cinza)
    img_contraste = enhancer.enhance(2.0)
    return img_contraste


def executar_ocr_pdf(arquivo_bytes: bytes) -> str:
    """Converte páginas do PDF em imagens (300 DPI) e aplica Tesseract OCR em português."""
    texto_ocr = ""
    imagens = convert_from_bytes(arquivo_bytes, dpi=300)
    
    barra_progresso = st.progress(0, text="PDF em imagem detectado. Executando leitura via OCR...")
    total_paginas = len(imagens)
    
    for idx, img in enumerate(imagens):
        img_tratada = preprocessar_imagem_ocr(img)
        texto_pagina = pytesseract.image_to_string(img_tratada, lang="por", config="--psm 6")
        texto_ocr += f"\n--- Página {idx + 1} (OCR) ---\n" + texto_pagina
        barra_progresso.progress((idx + 1) / total_paginas, text=f"Processando página {idx + 1} de {total_paginas} via OCR...")
    
    barra_progresso.empty()
    return texto_ocr


def interpretar_texto_fatura(texto_completo: str, metodo_extracao: str) -> dict:
    """Aplica Regex financeiro sobre o texto extraído (nativo ou OCR)."""
    texto_limpo = re.sub(r'(\d), (\d{2})', r'\1,\2', texto_completo)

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
    
    # Busca lançamentos parcelados (ex: 02/10, 03/12)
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
        "texto_bruto": texto_limpo,
        "metodo_extracao": metodo_extracao,
        "valor_total": valor_total,
        "valor_minimo": valor_minimo,
        "taxa_juros_mensal": taxa_juros,
        "saldo_parcelado_futuro": saldo_parcelado_futuro,
        "qtd_parcelamentos": len(parcelas_encontradas)
    }


def extrair_dados_pdf(arquivo_bytes: bytes, forcar_ocr: bool = False) -> dict:
    """Tenta extração nativa via pdfplumber; aciona OCR automaticamente se for imagem."""
    texto_nativo = ""
    
    if not forcar_ocr:
        with pdfplumber.open(io.BytesIO(arquivo_bytes)) as pdf:
            for pagina in pdf.pages:
                texto_pagina = pagina.extract_text()
                if texto_pagina:
                    texto_nativo += texto_pagina + "\n"
    
    caracteres_uteis = len(re.sub(r'\s+', '', texto_nativo))
    
    if caracteres_uteis >= 50 and not forcar_ocr:
        return interpretar_texto_fatura(texto_nativo, "Texto Nativo (PDF Digital)")
    else:
        texto_ocr = executar_ocr_pdf(arquivo_bytes)
        return interpretar_texto_fatura(texto_ocr, "OCR (PDF Escaneado / Imagem)")


def extrair_dados_imagem(arquivo_bytes: bytes) -> dict:
    """Permite upload direto de prints de tela ou fotos (PNG, JPG, JPEG)."""
    img = Image.open(io.BytesIO(arquivo_bytes))
    img_tratada = preprocessar_imagem_ocr(img)
    texto_ocr = pytesseract.image_to_string(img_tratada, lang="por", config="--psm 6")
    return interpretar_texto_fatura(texto_ocr, "OCR Direto (Imagem/Print)")


def extrair_dados_csv(arquivo_bytes: bytes) -> dict:
    """Lê faturas exportadas em CSV."""
    df = pd.read_csv(io.BytesIO(arquivo_bytes))
    df.columns = [c.lower().strip() for c in df.columns]
    
    col_valor = next((c for c in df.columns if 'valor' in c or 'amount' in c or 'value' in c), None)
    if not col_valor:
        raise ValueError("Não foi possível identificar a coluna de valores no CSV.")
    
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
        "texto_bruto": df.to_string(),
        "metodo_extracao": "Planilha Estruturada (CSV)",
        "valor_total": float(total),
        "valor_minimo": float(total * 0.15),
        "taxa_juros_mensal": 14.5,
        "saldo_parcelado_futuro": 0.0,
        "qtd_parcelamentos": 0
    }


def calcular_parcela_price(principal: float, taxa_mensal_pct: float, meses: int) -> float:
    """Calcula prestação fixa pela Tabela Price."""
    if taxa_mensal_pct == 0:
        return principal / meses
    i = taxa_mensal_pct / 100.0
    return principal * (i * (1 + i)**meses) / ((1 + i)**meses - 1)


# ================= INTERFACE DO USUÁRIO =================
st.title("💳 Diagnóstico de Fatura & Plano de Quitação Seguro")
st.markdown("Análise técnica de endividamento em cartão de crédito com **OCR híbrido** e **blindagem do mínimo existencial**.")

with st.sidebar:
    st.header("1. Orçamento de Sobrevivência")
    renda_liquida = st.number_input("Renda Líquida Mensal (R$)", min_value=0.0, value=3500.0, step=100.0)
    
    st.subheader("Despesas Essenciais (Intocáveis)")
    moradia = st.number_input("Aluguel / Condomínio / IPTU (R$)", min_value=0.0, value=1000.0, step=50.0)
    alimentacao = st.number_input("Supermercado / Alimentação Básica (R$)", min_value=0.0, value=800.0, step=50.0)
    contas_basicas = st.number_input("Água, Luz, Gás, Internet (R$)", min_value=0.0, value=350.0, step=20.0)
    saude_transporte = st.number_input("Saúde, Remédios e Transporte (R$)", min_value=0.0, value=450.0, step=20.0)
    reserva_dia_a_dia = st.number_input("Margem Livre para Dia a Dia / Imprevistos (R$)", min_value=0.0, value=300.0, step=50.0)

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

# Área Principal: Upload e Processamento
st.header("2. Upload da Fatura do Cartão")
col_up, col_opt = st.columns([3, 1])
with col_up:
    arquivo = st.file_uploader(
        "Envie o arquivo da fatura (PDF nativo, PDF escaneado, Print PNG/JPG ou CSV)", 
        type=["pdf", "csv", "png", "jpg", "jpeg"]
    )
with col_opt:
    st.write("")
    st.write("")
    forcar_ocr = st.checkbox("Forçar leitura via OCR", help="Marque se o PDF tiver fontes corrompidas na extração padrão.")

if arquivo is not None:
    bytes_data = arquivo.read()
    nome_arq = arquivo.name.lower()
    
    try:
        if nome_arq.endswith(".pdf"):
            dados = extrair_dados_pdf(bytes_data, forcar_ocr=forcar_ocr)
        elif nome_arq.endswith((".png", ".jpg", ".jpeg")):
            dados = extrair_dados_imagem(bytes_data)
        else:
            dados = extrair_dados_csv(bytes_data)
        
        st.success(f"Arquivo **{arquivo.name}** processado via **{dados['metodo_extracao']}**!")
        
        st.subheader("3. Conferência dos Dados Extraídos da Fatura")
        col1, col2, col3, col4 = st.columns(4)
        with col1:
            fatura_atual = st.number_input("Fatura Atual (R$)", value=float(dados["valor_total"]), step=50.0)
        with col2:
            parcelado_futuro = st.number_input("Parcelas Futuras a Vencer (R$)", value=float(dados["saldo_parcelado_futuro"]), step=50.0)
        with col3:
            juros_rotativo = st.number_input("Juros Rotativo (% a.m.)", value=float(dados["taxa_juros_mensal"]), step=0.5)
        with col4:
            divida_total_real = fatura_atual + parcelado_futuro
            st.metric("Passivo Total no Cartão", f"R$ {divida_total_real:,.2f}")

        st.divider()
        st.header("4. Estratégias Recomendadas de Quitação")

        if divida_total_real <= 0:
            st.info("Nenhum saldo devedor identificado automaticamente. Ajuste os valores acima manualmente.")
        elif capacidade_pagamento <= 0:
            st.error(
                "🚨 **ALERTA DE SUPERENDIVIDAMENTO CRÍTICO:** Suas despesas essenciais já consomem 100% da sua renda líquida. "
                "**NÃO pague o mínimo do cartão** retirando dinheiro da alimentação ou moradia."
            )
            st.markdown("""
            **Plano de Ação Imediato:**
            1. **Suspensão Temporária de Pagamentos Não Essenciais:** Priorize 100% da renda para sua subsistência.
            2. **Revisão de Gastos:** Busque reduzir despesas variáveis ou gerar renda extra antes de assumir qualquer acordo.
            3. **Repactuação Judicial/Procon (Lei 14.181/2021):** Solicite audiência de conciliação global exigindo carência de 180 dias para início dos pagamentos.
            """)
        else:
            if fatura_atual <= capacidade_pagamento:
                st.success("✅ **Cenário Ideal — Quitação Integral à Vista:** Sua Capacidade Real de Pagamento cobre 100% da fatura atual sem comprometer seu dia a dia.")
            else:
                st.warning(
                    f"⚠️ **Risco de Bola de Neve:** A fatura atual (R$ {fatura_atual:,.2f}) supera sua capacidade mensal segura (R$ {capacidade_pagamento:,.2f}). "
                    "Pagar o mínimo no rotativo multiplicará essa dívida rapidamente."
                )

                tab1, tab2, tab3 = st.tabs([
                    "Opção A: Parcelamento / Troca de Dívida",
                    "Opção B: Plano Lei do Superendividamento (Até 60x)",
                    "Opção C: Suspensão & Quitação com Deságio"
                ])

                with tab1:
                    st.subheader("Substituição de Dívida Cara por Parcelamento Fixo")
                    taxa_negociada = st.slider("Taxa de juros estimada para acordo/empréstimo consignado (% a.m.)", 1.5, 9.0, 3.5, 0.1)
                    
                    prazo_viavel = None
                    for m in range(6, 49):
                        parc = calcular_parcela_price(divida_total_real, taxa_negociada, m)
                        if parc <= capacidade_pagamento:
                            prazo_viavel = (m, parc)
                            break
                    
                    if prazo_viavel:
                        st.success(f"Viável em **{prazo_viavel[0]} parcelas de R$ {prazo_viavel[1]:,.2f}** (dentro do seu teto de R$ {capacidade_pagamento:,.2f}/mês).")
                        st.write(f"**Custo Total Final:** R$ {(prazo_viavel[0] * prazo_viavel[1]):,.2f} | **Sobra garantida para o dia a dia:** R$ {(renda_liquida - custo_protegido - prazo_viavel[1]):,.2f}/mês.")
                    else:
                        st.error("Mesmo em 48 meses a essa taxa, a parcela ultrapassa sua margem segura. Veja as Opções B ou C.")

                with tab2:
                    st.subheader("Repactuação Global (Lei nº 14.181/2021)")
                    st.write("Na conciliação pelo Procon, Defensoria ou Juizado, busca-se o congelamento de encargos abusivos e parcelamento em até 60 meses.")
                    
                    parcela_60x = calcular_parcela_price(divida_total_real, 1.0, 60)
                    if parcela_60x <= capacidade_pagamento:
                        st.info(f"Proposta-base para audiência: **60 parcelas de R$ {parcela_60x:,.2f}** (com pedido de carência de até 180 dias para a 1ª parcela).")
                    else:
                        st.warning(f"Mesmo em 60x (R$ {parcela_60x:,.2f}), o valor excede sua CRP de R$ {capacidade_pagamento:,.2f}. O plano deverá limitar a parcela exatamente a **R$ {capacidade_pagamento:,.2f}** com desconto no principal.")

                with tab3:
                    st.subheader("Estratégia de Acúmulo de Reserva e Acordo à Vista")
                    st.write("Quando os juros do banco inviabilizam o parcelamento sem sacrificar o sustento:")
                    desconto_alvo = st.slider("Meta de desconto sobre o valor original (Haircut %)", 40, 85, 65, 5)
                    valor_alvo_acordo = divida_total_real * (1 - desconto_alvo / 100.0)
                    meses_poupanca = int(valor_alvo_acordo / capacidade_pagamento) + 1

                    st.markdown(f"""
                    * **Valor Alvo para Quitação:** R$ {valor_alvo_acordo:,.2f} (deságio de {desconto_alvo}% sobre o principal).
                    * **Tempo para formar a reserva:** Poupar **R$ {capacidade_pagamento:,.2f}/mês** em conta separada (Tesouro Selic / CDB 100% CDI) por **{meses_poupanca} meses**.
                    * **Regra de Ouro:** Não aceite parcelamentos intermediários durante esse período; aguarde feirões (Serasa/Consumidor.gov.br) com o dinheiro em mãos para liquidar à vista.
                    """)

        with st.expander("🔍 Ver texto bruto extraído da fatura (Auditoria)"):
            st.text(dados["texto_bruto"][:4000])

    except Exception as e:
        st.error(f"Erro ao processar o arquivo: {e}")
        st.info("Dica: Verifique se os pacotes packages.txt e requirements.txt estão configurados no servidor.")
