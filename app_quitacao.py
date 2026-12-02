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


def gerar_minuta_peticao_14181(
    destinatario: str,
    nome_autor: str,
    cpf_autor: str,
    profissao_autor: str,
    endereco_autor: str,
    cidade_uf: str,
    renda: float,
    moradia: float,
    alimentacao: float,
    contas_basicas: float,
    saude_transporte: float,
    reserva_dia_a_dia: float,
    custo_protegido: float,
    crp: float,
    df_credores: pd.DataFrame,
    prazo_meses: int,
    carencia_dias: int
) -> str:
    """Gera minuta estruturada de Petição Inicial / Requerimento de Repactuação (Art. 104-A CDC)."""
    data_hoje = datetime.now().strftime("%d/%m/%Y")
    passivo_total = df_credores["Dívida Total (R$)"].sum() if not df_credores.empty else 0.0

    # Monta qualificação dos requeridos e tabela demonstrativa
    lista_requeridos_txt = ""
    tabela_rateio_txt = (
        f"{'CREDOR':<24} | {'MODALIDADE':<20} | {'SALDO DEVEDOR':>14} | {'PESO':>7} | {'PARCELA PROPOSTA':>16}\n"
        + "-" * 90 + "\n"
    )

    if not df_credores.empty and passivo_total > 0:
        for idx, row in df_credores.iterrows():
            banco = str(row["Banco / Credor"])
            mod = str(row["Modalidade"])
            divida = float(row["Dívida Total (R$)"])
            peso = float(row["Peso na Dívida (%)"])
            teto_mensal = float(row["Teto Mensal Rateado (R$)"])

            lista_requeridos_txt += f"{idx + 1}. {banco} (Pessoa Jurídica de Direito Privado - Instituição Financeira);\n"
            tabela_rateio_txt += (
                f"{banco[:24]:<24} | {mod[:20]:<20} | R$ {divida:>11,.2f} | {peso:>6.2f}% | R$ {teto_mensal:>13,.2f}\n"
            )
    else:
        lista_requeridos_txt = "1. [INSERIR NOME DOS BANCOS / INSTITUIÇÕES FINANCEIRAS CREDORAS];\n"
        tabela_rateio_txt += "[Nenhuma dívida consolidada carregada no simulador]\n"

    tabela_rateio_txt += "-" * 90 + "\n"
    tabela_rateio_txt += f"{'TOTAL CONSOLIDADO':<47} | R$ {passivo_total:>11,.2f} | 100.00% | R$ {crp:>13,.2f}\n"

    return f"""{destinatario.upper()}

Processo nº: [DISTRIBUIÇÃO POR DEPENDÊNCIA / NOVO]
Procedimento: Repactuação de Dívidas por Superendividamento (Arts. 104-A a 104-C do CDC — Lei nº 14.181/2021)


{nome_autor.upper()}, [nacionalidade], [estado civil], {profissao_autor}, inscrito(a) no CPF sob o nº {cpf_autor}, residente e domiciliado(a) em {endereco_autor}, vem, respeitosamente, à presença de Vossa Excelência / Vossa Senhoria, propor a presente:

AÇÃO DE REPACTUAÇÃO DE DÍVIDAS POR SUPERENDIVIDAMENTO
(Com Pedido de Tutela de Urgência e Designação de Audiência Conciliatória Global — Art. 104-A do CDC)

em face dos seguintes credores quirografários / de consumo:
{lista_requeridos_txt}
pelos fatos e fundamentos jurídicos a seguir expostos:

I. DA GRATUIDADE DA JUSTIÇA (Art. 98 do CPC — aplicável na esfera judicial)
Inicialmente, declara o(a) Requerente, sob as penas da lei, que não possui condições financeiras de arcar com as custas processuais e honorários advocatícios sem prejuízo do próprio sustento e de sua família, conforme demonstrativo orçamentário anexo, fazendo jus aos benefícios da Justiça Gratuita.

II. DOS FATOS E DA CONFIGURAÇÃO DO SUPERENDIVIDAMENTO (Art. 54-A, § 1º, do CDC)
O(A) Requerente é consumidor(a) pessoa natural, de boa-fé, que contraiu obrigações financeiras oriundas de relações de consumo (cartões de crédito e operações de crédito pessoal sem garantia real) junto às instituições requeridas.

Em razão da incidência cumulativa de encargos remuneratórios e moratórios elevados (efeito bola de neve do crédito rotativo e parcelamentos sucessivos), o comprometimento mensal de suas obrigações atingiu o montante global de R$ {passivo_total:,.2f}, tornando manifestamente impossível o pagamento da totalidade das dívidas sem comprometer o seu mínimo existencial.

III. DO ORÇAMENTO DE SUBSISTÊNCIA E DA CAPACIDADE REAL DE PAGAMENTO
Conforme comprovantes anexos (contracheques/extratos e contas de consumo), a realidade financeira mensal do(a) Requerente obedece à seguinte estrutura:

1. Renda Líquida Mensal Comprovada: R$ {renda:,.2f}
2. Despesas Essenciais de Subsistência (Mínimo Existencial Protegido):
   • Moradia (Aluguel / Condomínio / IPTU): R$ {moradia:,.2f}
   • Alimentação Básica e Supermercado: R$ {alimentacao:,.2f}
   • Serviços Essenciais (Água, Energia, Gás, Internet): R$ {contas_basicas:,.2f}
   • Saúde, Medicamentos e Transporte: R$ {saude_transporte:,.2f}
   • Margem Mínima para Despesas Correntes do Dia a Dia: R$ {reserva_dia_a_dia:,.2f}
   -> Total do Custo de Subsistência Protegido: R$ {custo_protegido:,.2f}

3. Capacidade Real de Pagamento (CRP) Disponível para Credores: R$ {crp:,.2f}/mês.

IV. DO DIREITO E DA PRESERVAÇÃO DO MÍNIMO EXISTENCIAL
A Lei nº 14.181/2021 alterou o Código de Defesa do Consumidor para instituir mecanismos de prevenção e tratamento do superendividamento, consagrando como princípio fundamental a preservação do mínimo existencial (art. 6º, XI e XII, e art. 54-A do CDC, regulamentados pelo Decreto nº 11.567/2023).

Nos termos do art. 104-A do CDC, a requerimento do consumidor superendividado, deverá ser instaurado processo de repactuação de dívidas, com vistas à realização de audiência conciliatória presidida pelo juiz (ou órgão integrante do Sistema Nacional de Defesa do Consumidor — Procon, art. 104-C), na qual o consumidor apresentará proposta de plano de pagamento com prazo máximo de 5 (cinco) anos (60 meses), preservados o mínimo existencial, as garantias e as formas de pagamento originalmente pactuadas.

V. DO PLANO DE PAGAMENTO PROPOSTO (RATEIO PROPORCIONAL — PRO-RATA)
Respeitando a isonomia entre os credores quirografários e o teto mensal seguro de R$ {crp:,.2f}, o(a) Requerente apresenta proposta de plano de pagamento em {prazo_meses} parcelas mensais, com carência inicial de {carencia_dias} dias para o vencimento da primeira parcela (art. 104-A, § 4º, I, do CDC), rateado proporcionalmente ao peso de cada crédito no passivo global:

{tabela_rateio_txt}

VI. DA TUTELA DE URGÊNCIA (Art. 300 do CPC c/c Art. 104-A do CDC)
Enquanto se aguarda a realização da audiência global de conciliação, a manutenção de descontos automáticos em conta-corrente/salário ou cobranças executivas inviabiliza a própria subsistência do(a) Requerente e esvazia a utilidade do plano coletivo. Presentes a probabilidade do direito (documentação contábil e contracheques) e o perigo de dano (comprometimento alimentar), requer-se a suspensão imediata de descontos em conta-corrente referentes aos contratos objeto desta ação até a audiência conciliatória.

VII. DOS PEDIDOS
Diante do exposto, requer:
a) A concessão dos benefícios da Gratuidade da Justiça, nos termos do art. 98 do CPC;
b) O deferimento da tutela de urgência para determinar que as instituições requeridas se abstenham de efetuar débitos automáticos em conta-corrente/salário relativos aos contratos listados até a realização da audiência global;
c) A designação de audiência de conciliação global (art. 104-A do CDC), citando/notificando todos os credores para comparecimento, sob pena de suspensão da exigibilidade do débito, interrupção dos encargos da mora e sujeição compulsória ao plano de pagamento (art. 104-A, § 2º, do CDC);
d) A homologação do plano de pagamento em {prazo_meses} parcelas mensais no teto global de R$ {crp:,.2f}/mês (rateado proporcionalmente conforme tabela acima), com carência de {carencia_dias} dias e exclusão do nome do(a) Requerente dos cadastros de inadimplentes (SPC/Serasa) após a homologação (art. 104-A, § 4º, II, do CDC);
e) Caso não haja êxito na conciliação em relação a algum credor, a instauração imediata da fase de revisão e integração dos contratos por superendividamento (art. 104-B do CDC), com plano judicial compulsório.

Dá-se à causa o valor de R$ {passivo_total:,.2f}.

Termos em que,
Pede deferimento.

{cidade_uf}, {data_hoje}.


____________________________________________________
{nome_autor}
[Advogado(a) / OAB nº _______ — se assistido por advogado]
"""


# ================= INTERFACE DO USUÁRIO =================
st.title("💳 Diagnóstico Multicredores, Rateio & Rito Lei 14.181/2021")
st.markdown(
    "Consolidação de **cartões e empréstimos pessoais** com **OCR híbrido**, "
    "**rateio proporcional**, **guia do rito da Lei do Superendividamento** e **minuta jurídica automática**."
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
