"""
Processador de faturas da EQUATORIAL (Goiás) — portado fielmente do notebook
`proc_equatorial.ipynb` (v4). A lógica de extração (regexes) é idêntica à do
notebook validado; aqui apenas reorganizamos em funções reutilizáveis pela
interface, expondo `processar_pdf(path)` que devolve as linhas de uma fatura.
"""
from __future__ import annotations

import os
import re
import unicodedata

import pdfplumber

FORNECEDOR = "EQUATORIAL"

MESES = {'JAN': '01', 'FEV': '02', 'MAR': '03', 'ABR': '04', 'MAI': '05', 'JUN': '06',
         'JUL': '07', 'AGO': '08', 'SET': '09', 'OUT': '10', 'NOV': '11', 'DEZ': '12'}


def extrair_texto_info(pdf_path):
    """
    Concatena APENAS as páginas úteis (que começam com 'ENDEREÇO DE ENTREGA:').
    Devolve (texto, usou_ocr).
    """
    with pdfplumber.open(pdf_path) as pdf:
        pages = [unicodedata.normalize('NFC', pg.extract_text() or '')
                 for pg in pdf.pages]
    util = [pg for pg in pages
            if re.match(r'ENDERE[ÇC]O DE ENTREGA:', pg.strip(), re.IGNORECASE)]
    texto = '\n'.join(util) if util else '\n'.join(pages)
    if len(texto.strip()) >= 100:
        return texto, False
    # PDF escaneado (ex.: faturas CELG-D antigas): OCR página a página,
    # como no processador da CHESP.
    from . import ocr
    if not ocr.configurar_ocr():
        raise RuntimeError(
            f"O PDF '{os.path.basename(pdf_path)}' é escaneado e precisa de OCR, "
            "mas o motor de OCR (Tesseract) não foi encontrado.")
    import fitz  # PyMuPDF
    import pytesseract
    from PIL import Image
    paginas_ocr = []
    with fitz.open(pdf_path) as doc:
        for pg in doc:
            pix = pg.get_pixmap(dpi=200)
            img = Image.frombytes('RGB', [pix.width, pix.height], pix.samples)
            paginas_ocr.append(unicodedata.normalize(
                'NFC', pytesseract.image_to_string(img, lang='por', config='--psm 6')))
    return '\n'.join(paginas_ocr), True


def extrair_texto(pdf_path):
    return extrair_texto_info(pdf_path)[0]


# Assinatura do texto EMBARALHADO do layout de 2022, em que a tabela de medição
# e a de itens ficam lado a lado na página: quando duas linhas de tabelas
# diferentes caem na mesma altura, o pdfplumber intercala os caracteres das
# duas ("1 1 1 1 6 6 3 3 8 8 5 5 0 0 5 5 - - 7 7 E E N N E E R R …") e a linha
# de medição inteira se perde. Doze tokens de um só caractere seguidos não
# ocorrem em texto normal de fatura.
_RE_TEXTO_EMBARALHADO = re.compile(r'(?:^|\s)(?:\S ){12,}\S')


def extrair_texto_recortado(pdf_path):
    """
    Texto só da COLUNA DA ESQUERDA de cada página (até o início do cabeçalho
    'Itens da Fatura'), onde fica a tabela de medição no layout de 2022.
    Recortar antes de extrair impede a intercalação com a tabela de itens.
    """
    partes = []
    with pdfplumber.open(pdf_path) as pdf:
        for pg in pdf.pages:
            x_corte = None
            for w in pg.extract_words():
                if w['text'] == 'Itens':
                    x_corte = w['x0']
                    break
            if x_corte is None:
                x_corte = pg.width * 0.5
            rec = pg.crop((0, 0, max(x_corte - 2, 50), pg.height))
            partes.append(unicodedata.normalize('NFC', rec.extract_text() or ''))
    return '\n'.join(partes)


def extrair_texto_visivel(pdf_path):
    """
    Texto só da área VISÍVEL de cada página; None quando nenhuma página tem
    texto fora dela (aí o texto seria o mesmo de `extrair_texto`).

    Em faturas de 2022 com itens que não cabem na 1ª página, o PDF traz o
    conteúdo da página de continuação DUAS vezes: escrito fora da área da 1ª
    página (invisível para quem abre o PDF, mas presente no texto) e de novo,
    visível, na 2ª página. Lendo o texto inteiro, os itens da continuação
    ("VALOR CORREÇÃO IPCA.", juros, multas…) entravam em dobro.
    """
    paginas, tem_fora = [], False
    with pdfplumber.open(pdf_path) as pdf:
        for pg in pdf.pages:
            x0, topo, x1, base = pg.bbox
            if any(w['top'] >= base or w['bottom'] <= topo or w['x0'] >= x1 or w['x1'] <= x0
                   for w in pg.extract_words()):
                tem_fora = True
            paginas.append(unicodedata.normalize('NFC', pg.crop(pg.bbox).extract_text() or ''))
    if not tem_fora:
        return None
    util = [pg for pg in paginas
            if re.match(r'ENDERE[ÇC]O DE ENTREGA:', pg.strip(), re.IGNORECASE)]
    return '\n'.join(util) if util else '\n'.join(paginas)


def pf(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    s = str(s).strip().rstrip('%').replace('.', '').replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return None


def get(pattern, text, group=1, default=None, flags=re.IGNORECASE | re.DOTALL):
    m = re.search(pattern, text, flags)
    return m.group(group).strip() if m else default


def fmt_br(d):
    if not d:
        return None
    p = d.split('/')
    return f"{p[2]}-{p[1]}-{p[0]}" if len(p) == 3 else d


# ──────────────────────────────────────────────────────────────────────────────
# 1. FATURA
# ──────────────────────────────────────────────────────────────────────────────
def _extrair_id_uc(texto):
    m = re.search(r'^(\d{4,})\s+Consulte', texto, re.MULTILINE | re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r'Consulte pela Chave[^\n]*\n(\d{4,})\s', texto, re.IGNORECASE)
    if m:
        return m.group(1)
    # Formatos antigos (a UC não fica junto de "Consulte"):
    #  Out/2023 ("Número da UC"): UC ao fim da linha de PERDAS.
    m = re.search(r'PERDAS DE TRANSFORMA[ÇC][ÃA]O\s*/\s*RAMAL:\s*[\d.,]+\s*%\s+(\d{6,})',
                  texto, re.IGNORECASE)
    if m:
        return m.group(1)
    #  2022 até ~mai/2023 ("Instalação/Unidade Consumidora"): UC antes de "NOTA FISCAL Nº".
    m = re.search(r'(?<!\d)(\d{8,12})\s+NOTA FISCAL\s*N', texto, re.IGNORECASE)
    if m:
        return m.group(1)
    #  Layout antigo (DANF3E 2022–mai/2023): a UC fica SOZINHA numa linha do
    #  cabeçalho, entre a razão social e o endereço — sempre ANTES da linha
    #  "NOTA FISCAL Nº" (confirmado pelo bloco 'CADASTRO RATEIO GERAÇÃO: UC <n>'
    #  das faturas SCEE). Linhas só-dígitos DEPOIS dessa âncora (ex.: código de
    #  rota "2535528"/"194170") não são a UC, por isso o corte no cabeçalho.
    m_nf = re.search(r'NOTA FISCAL\s*N', texto, re.IGNORECASE)
    if m_nf:
        soltas = re.findall(r'^\s*(\d{5,12})\s*$', texto[:m_nf.start()], re.MULTILINE)
        if soltas:
            return soltas[-1]
    #  Set–out/2023 ("Segunda via"): a UC vem COLADA ao fim da linha do CEP do
    #  cabeçalho ("CEP: 74140110 GOIANIA GO BRASIL 10029747412"). Exige 8–12
    #  dígitos para não confundir com o nº do cliente (194170 / 2535528, 6–7).
    m = re.search(r'^CEP:\s*\d{5,8}[^\n]*?BRASIL\s+(\d{8,12})\s*$', texto,
                  re.IGNORECASE | re.MULTILINE)
    if m:
        return m.group(1)
    #  Faturas CELG-D escaneadas (texto de OCR, com ruído): UC logo após o
    #  rótulo 'UNIDADE CONSUMIDORA'.
    m = re.search(r'UNIDADE CONSUMIDORA[^\d]{0,60}?(\d{8,12})', texto, re.IGNORECASE)
    if m:
        return m.group(1)
    m = re.search(r'\b(\d{1,3}(?:\.\d{3})+\.\d{3}-\d{2}|\d{1,3}\.\d{3}\.\d{3}-\d{2})\b', texto)
    if m:
        return m.group(1)
    return None


def extrair_scee(texto):
    """
    Extrai do bloco 'INFORMAÇÕES DO SCEE' (presente apenas em UCs do SCEE):
      - ciclo : ciclo de geração no formato AAAA_MM (de '(M/AAAA)').
      - total : valor após 'SALDO KWH:' quando é um número único, ou o valor de
                'ATV:' (os dois casos são equivalentes; o rótulo ATV é descartado).
      - p/fp/hr : valores de 'P=', 'FP=', 'HR=' quando o saldo vem por posto
                  (ex.: 'P=0,00, FP=51.271,68, HR=0,00').
    Devolve (ciclo, total, p, fp, hr); campos ausentes vêm como None.
    """
    ciclo = total = p = fp = hr = None
    m = re.search(r'GERA[ÇC][ÃA]O\s+CICLO\s*\((\d{1,2})/(\d{4})\)', texto, re.IGNORECASE)
    if m:
        ciclo = f"{m.group(2)}_{int(m.group(1)):02d}"

    # DOTALL: o bloco 'SALDO KWH: P=.., FP=.., HR=..' pode quebrar em duas linhas
    # (ex.: HR na linha de baixo). Sem cruzar a quebra, o HR ficava sem preencher.
    ms = re.search(
        r'\bSALDO\s+KWH:\s*(.*?)(?:,?\s*SALDO\s+A\s+EXPIRAR|,?\s*CADASTRO|$)',
        texto, re.IGNORECASE | re.DOTALL)
    if ms:
        seg = ms.group(1).strip().rstrip(',').strip()
        num = r'(-?\d[\d.]*,\d{2})'

        def _val(chave):
            mm = re.search(rf'\b{chave}\s*[:=]\s*{num}', seg, re.IGNORECASE)
            return mm.group(1) if mm else None

        p, fp, hr = _val('P'), _val('FP'), _val('HR')
        atv = _val('ATV')
        if atv:                                  # 'SALDO KWH: ATV: <num>'
            total = atv
        elif p is None and fp is None and hr is None:
            # 'SALDO KWH: <num>' — segmento é apenas o número.
            mm = re.match(rf'^{num}', seg)
            total = mm.group(1) if mm else None
    return ciclo, total, p, fp, hr


def extrair_fatura(texto, pdf_path, numero_forcado=None):
    numero_fatura = numero_forcado or os.path.splitext(os.path.basename(pdf_path))[0]
    if not numero_fatura.isdigit():
        # canhoto: 'data numero MMM/AAAA' (grupo B) ou 'data numero data' (grupo A)
        m = (re.search(r'\d{2}/\d{2}/\d{4}\s+(\d{10,})\s+[A-Z]{3}/\d{4}', texto)
             or re.search(r'\d{2}/\d{2}/\d{4}\s+(\d{10,})\s+\d{2}/\d{2}/\d{4}', texto))
        if m:
            numero_fatura = m.group(1)
        else:
            # último recurso: número isolado de 13 dígitos iniciando pelo ano
            m = re.search(r'(?<![\d.])(20\d{11})(?![\d.])', texto)
            if m:
                numero_fatura = m.group(1)
    # id_fatura recebe prefixo da fornecedora; numero_fatura preserva o valor
    # original (= nome do PDF no Drive, usado na busca do link).
    id_fatura = f"{FORNECEDOR}_{numero_fatura}"

    id_uc = _extrair_id_uc(texto)
    scee_ciclo, scee_tot, scee_p, scee_fp, scee_hr = extrair_scee(texto)
    emissao = get(r'DATA DE EMISS[ÃA]O:\s*(\d{2}/\d{2}/\d{4})', texto)
    m_comp = re.search(r'\b(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)/(\d{4})\b', texto, re.IGNORECASE)
    if not m_comp:
        # OCR de fatura escaneada: a barra vira ruído ("JANI2023", "JAN12023").
        m_comp = re.search(r'\b(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)[^\s\d]?(\d{4})\b',
                           texto, re.IGNORECASE)
    competencia = f"{m_comp.group(2)}-{MESES[m_comp.group(1).upper()]}" if m_comp else None
    venc = get(r'(?:JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)/\d{4}\s+(\d{2}/\d{2}/\d{4})', texto)
    if not venc:
        venc = get(r'(?:JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)[^\s\d]?\d{4}\s+(\d{2}/\d{2}/\d{4})',
                   texto)
    valor = get(r'R\$\*+([\d.,]+)', texto)
    if valor is None:
        # OCR: ruído entre o R$ e o valor ("R$º******2.464,09"); exige junção sem
        # espaço para não capturar valores soltos como "R$ 748,52311" (VRC).
        valor = get(r'R\$\S{0,12}?(\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)', texto)
    numero_nf = get(r'NOTA FISCAL N[º°O\s]+(\d+)', texto)
    serie_nf = get(r'NOTA FISCAL[^-]+-\s*S[ÉE]RIE\s+(\d+)', texto) or '0'

    m_ch = re.search(r'chave de acesso:\s*\n?\s*(\d{44})', texto, re.IGNORECASE)
    chave = m_ch.group(1) if m_ch else None

    m_pr = re.search(r'Protocolo de autoriza[çc][ãa]o:\s*(\d+)', texto, re.IGNORECASE)
    protocolo = m_pr.group(1) if m_pr else None
    m_dh = re.search(r'Protocolo[^\n]+?(\d{2}/\d{2}/\d{4})\s+[àa]s\s+(\d{2}:\d{2})', texto, re.IGNORECASE)
    data_hora_protocolo = (fmt_br(m_dh.group(1)) + ' ' + m_dh.group(2)) if m_dh else None

    classif = get(r'Classifica[çc][ãa]o:\s*(.+?)\s+Tipo de [Ff]ornecimento:', texto)
    if not classif:
        classif = get(r'Classifica[çc][ãa]o:\s*([^\n]+)', texto)
    tipo_forn = get(r'Tipo de [Ff]ornecimento:\s*(\S+)', texto)
    m_cab = None
    if not classif:
        # layout antigo: cabeçalho "B B3 PODER PÚBLICO - ESTADUAL CONVENCIONAL
        # TRIFÁSICO <datas de leitura>" (grupo, subgrupo, classificação,
        # modalidade, fases) — sem os rótulos "Classificação:"/"Tipo de". O
        # código de grupo/subgrupo (ex.: "B B3") entra junto no group(1) —
        # sem isso, classificacao_tarifaria saía incompleta ("PODER PÚBLICO -
        # ESTADUAL", sem o "B B3" na frente). Entre as FASES e a 1ª data pode
        # haver o "Nº de dias" da leitura colado ANTES dela (variante rara);
        # tolerar isso (grupo opcional, não usado aqui) evita que classif/
        # tipo_fornecimento falhem também — sem essa tolerância, a linha
        # inteira (inclusive campos que nada têm a ver com a leitura) ficava
        # em branco. UC do grupo A OPTANTE pela tarifa de um subgrupo B traz um
        # "OPT" entre grupo e subgrupo ("A OPT B3 PODER PÚBLICO - ESTADUAL
        # THS_VERDE TRIFÁSICO …"); sem aceitá-lo, classificacao_tarifaria E
        # tipo_fornecimento saíam vazios (o tipo só existe nesta linha, o
        # layout antigo não tem o rótulo "Tipo de Fornecimento:").
        m_cab = re.search(
            r'^([AB](?:\s+OPT)?\s+[AB]\d?\S*)\s+(.+?)\s+\S+\s+((?:MONO|BI|TRI)F[ÁA]SICO)\s+'
            r'(?:(\d{1,3})\s+)?(\d{2}/\d{2}/\d{4})', texto, re.MULTILINE | re.IGNORECASE)
        if m_cab:
            classif = f"{m_cab.group(1)} {m_cab.group(2).strip()}"
            if not tipo_forn:
                tipo_forn = m_cab.group(3).upper()
    tensao_nom = get(r'Tens[ãa]o Nominal Disp:\s*(\d+)\s*V', texto)
    tensao_min = get(r'Lim Min:\s*([\d.,]+)\s*V', texto)
    tensao_max = get(r'Lim Max:\s*([\d.,]+)\s*V', texto)

    # ── GRANDEZAS CONTRATADAS ──────────────────────────────────────────────
    # Sem o bloco de grandezas contratadas o campo fica NULO (não 0): zero é um
    # valor que a fatura pode imprimir de verdade, então usá-lo como "ausente"
    # apagaria a diferença entre "a fatura não traz o campo" e "a fatura diz 0".
    # EXCEÇÃO: UC do grupo A faturada SEM CONTRATO de demanda (itens "CONSUMO
    # S/ CONTRATO"/"DEMANDA S/ CONTRATO") — a caixa vem vazia justamente porque
    # não há demanda contratada, e o valor correto é 0.
    # TARIFA AZUL: a caixa traz DUAS demandas contratadas, com outros rótulos
    # ("DEMANDA NA PONTA - kW 400" / "DEMANDA FORA DE PONTA - kW 550"), e não o
    # "DEMANDA - kW" da tarifa verde. `demanda_contratada_kw` recebe a de FORA DE
    # PONTA (a que corresponde à demanda única da verde) e a de ponta vai para
    # `demanda_contratada_ponta_kw` (coluna que só existe em fatura azul).
    # MERCADO LIVRE: "DEMANDA LIVRE - kW 700". Só entram quando o rótulo
    # convencional não existe: fatura que já tinha demanda não muda.
    m_dem = re.search(r'DEMANDA\s*-\s*kW\s+(\d+(?:[.,]\d+)?)', texto, re.IGNORECASE)
    m_dem_fp = m_dem_p = None
    if not m_dem:
        m_dem_fp = re.search(r'DEMANDA\s+FORA\s+(?:DE\s+|DA\s+)?PONTA\s*-\s*kW\s+(\d+(?:[.,]\d+)?)', texto, re.IGNORECASE)
        m_dem_p = re.search(r'DEMANDA\s+(?:NA\s+|DE\s+)?PONTA\s*-\s*kW\s+(\d+(?:[.,]\d+)?)', texto, re.IGNORECASE)
    demanda_ponta = None
    if m_dem:
        demanda_cont = pf(m_dem.group(1))
    elif m_dem_fp or m_dem_p:
        demanda_cont = pf((m_dem_fp or m_dem_p).group(1))
        demanda_ponta = pf(m_dem_p.group(1)) if m_dem_p else None
    elif re.search(r'DEMANDA\s+LIVRE\s*-\s*kW\s+(\d+(?:[.,]\d+)?)', texto, re.IGNORECASE):
        demanda_cont = pf(re.search(r'DEMANDA\s+LIVRE\s*-\s*kW\s+(\d+(?:[.,]\d+)?)', texto, re.IGNORECASE).group(1))
    elif re.search(r'\b(?:DEMANDA|CONSUMO)\s+S/\s*CONTRATO\b', texto, re.IGNORECASE):
        demanda_cont = 0.0
    else:
        demanda_cont = None
    m_dem_g = re.search(r'DEMANDA\s+GERA[ÇC][ÃA]O\s*-\s*kW\s+(\d+(?:[.,]\d+)?)', texto, re.IGNORECASE)
    demanda_ger_cont = pf(m_dem_g.group(1)) if m_dem_g else None

    perdas = pf(get(r'PERDAS DE TRANSFORMA[ÇC][ÃA]O\s*/\s*RAMAL:\s*([\d.,]+)\s*%', texto))

    m_leit = re.search(
        r'(\d{2}/\d{2}/\d{4})\s+(\d{2}/\d{2}/\d{4})\s+(\d{1,3})\s+(\d{2}/\d{2}/\d{4})',
        texto)
    numero_dias_leit = int(m_leit.group(3)) if m_leit else None
    data_prox_leit = fmt_br(m_leit.group(4)) if m_leit else None
    if not m_leit and m_cab and m_cab.group(4):
        # Layout antigo, variante onde "Leitura anterior/atual" não aparecem
        # na sequência padrão (2 datas + dias + data) em nenhum lugar do
        # texto, mas "dias" e "próxima leitura" vêm colados ao fim da MESMA
        # linha do cabeçalho (grupo/subgrupo/classificação/fases). Recupera
        # pelo menos esses dois em vez de deixar as 4 colunas em branco;
        # leitura anterior/atual seguem None (não há como inferi-las com
        # segurança a partir só dessa linha).
        numero_dias_leit = int(m_cab.group(4))
        data_prox_leit = fmt_br(m_cab.group(5))
    fatura = {
        'id_fatura':                     id_fatura,
        'numero_fatura':                 numero_fatura,
        'arquivo_pdf':                   os.path.basename(pdf_path),
        'fornecedor':                    FORNECEDOR,
        'id_uc':                         id_uc,
        'data_emissao':                  fmt_br(emissao),
        'competencia':                   competencia,
        'data_vencimento':               fmt_br(venc),
        'valor_total_r$':                pf(valor),
        'numero_nf':                     numero_nf,
        'serie_nf':                      serie_nf,
        'cfop':                          '5258',
        'chave_acesso_nfe':              chave,
        'protocolo_autorizacao':         protocolo,
        'data_hora_protocolo':           data_hora_protocolo,
        'classificacao_tarifaria':       classif,
        'tipo_fornecimento':             tipo_forn,
        'tensao_nominal_v':              tensao_nom,
        'tensao_min_v':                  tensao_min,
        'tensao_max_v':                  tensao_max,
        'demanda_contratada_kw':         demanda_cont,
        'demanda_geracao_contratada_kw': demanda_ger_cont,
        'perdas_transformacao_pct':      perdas,
        'scee_geracao_ciclo':            scee_ciclo,
        'scee_saldo_kwh_total':          scee_tot,
        'scee_saldo_kwh_P':              scee_p,
        'scee_saldo_kwh_FP':             scee_fp,
        'scee_saldo_kwh_HR':             scee_hr,
        'data_leitura_anterior':         fmt_br(m_leit.group(1)) if m_leit else None,
        'data_leitura_atual':            fmt_br(m_leit.group(2)) if m_leit else None,
        'numero_dias_leitura':           numero_dias_leit,
        'data_proxima_leitura':          data_prox_leit,
        'mensagens_importantes':         extrair_mensagens(texto),
    }
    if demanda_ponta is not None:
        # só em fatura da tarifa azul: nas demais a chave nem existe, e o
        # resultado delas fica idêntico ao de antes desta coluna existir
        fatura['demanda_contratada_ponta_kw'] = demanda_ponta
    return fatura


# Caixa "MENSAGENS IMPORTANTES" (2025+) / "INFORMAÇÕES PARA O CLIENTE" (2023) /
# texto livre sob o total (2022). No texto achatado ela começa logo depois da
# linha do total a pagar ("AGO/2023 30/09/2023 R$***6.680,53" ou, no layout
# 2025+, "JUL/2026 R$***96,87 30/08/2026") e vai até a primeira linha de
# tabela: tributos, itens (linha com unidade + quantidade), cabeçalho da
# medição, histórico de consumo ou o quadro "Reservado ao Fisco".
_RE_MSG_INI = re.compile(
    r'^(?:JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)/\d{4}\s+'
    r'(?:\d{2}/\d{2}/\d{4}\s+)?R\$[^\n]*$', re.IGNORECASE | re.MULTILINE)
_RE_MSG_FIM = re.compile(
    r'^(?:PIS/PASEP|ICMS|COFINS|FORNECIMENTO|ITENS FINANCEIROS|Itens da Fatura'
    r'|Medidor\s+Grandezas|USO DA RESERVA|TIPOS DE|M[ÊE]S/ANO|TOTAL\b'
    r'|Cliente poder|\d+-\d+\s*(?:ENERGIA|DEMANDA|UFER|DMCR|CONSUMO))'
    r'|^[^\n]{2,90}?\s(?:kWh|kW|kVArh)\s[\d.,]+', re.IGNORECASE | re.MULTILINE)


def extrair_mensagens(texto):
    m0 = _RE_MSG_INI.search(texto)
    if not m0:
        return None
    resto = texto[m0.end():]
    m1 = _RE_MSG_FIM.search(resto)
    bloco = resto[:m1.start()] if m1 else resto[:1500]
    linhas = [' '.join(l.split()) for l in bloco.splitlines()]
    linhas = [l for l in linhas if l]
    return ' '.join(linhas)[:3000] if linhas else None


# ──────────────────────────────────────────────────────────────────────────────
# 2. CLIENTE
# ──────────────────────────────────────────────────────────────────────────────
UFS = (r'AC|AL|AM|AP|BA|CE|DF|ES|GO|MA|MG|MS|MT|PA|PB|PE|PI|PR|RJ|RN|RO|RR|RS|'
       r'SC|SE|SP|TO')


def _parse_cep_bloco(bloco):
    m = re.search(
        rf'CEP:\s*(\d{{8}})\s+([A-ZÀ-ÿ][A-ZÀ-ÿ\s]+?)\s+({UFS})\s+BRASIL',
        bloco, re.IGNORECASE)
    if m:
        return m.group(1), m.group(2).strip(), m.group(3).upper()
    m2 = re.search(
        rf'(?:Segunda via\s+)?([A-ZÀ-ÿ][A-ZÀ-ÿ\s]+?)\s+({UFS})\s+BRASIL',
        bloco)
    if m2:
        return None, m2.group(1).strip(), m2.group(2).upper()
    return None, None, None


def extrair_cliente(texto):
    id_uc = _extrair_id_uc(texto)
    razao = get(r'\n([A-ZÇÃÁÉÍÓÚÊÔÂ][A-ZÇÃÁÉÍÓÚÊÔÂ ]+?)\s*\nCNPJ/CPF:', texto)
    if not razao:
        # layout antigo: razão social e CNPJ na MESMA linha (canhoto da fatura)
        razao = get(r'\n([A-ZÇÃÁÉÍÓÚÊÔÂ][A-ZÇÃÁÉÍÓÚÊÔÂ .]+?)\s+CNPJ/CPF:', texto)
    cnpj = get(r'CNPJ/CPF:\s*([\d./-]+)', texto)

    cep = municipio = uf = None
    bloco_end = get(r'ENDERE[ÇC]O DE ENTREGA:[^\n]*\n((?:[^\n]+\n){2,5})', texto)
    if bloco_end:
        cep, municipio, uf = _parse_cep_bloco(bloco_end)
    if not cep and not municipio:
        bloco_cnpj = get(r'CNPJ/CPF:[^\n]+\n(.+?)PERDAS DE TRANSFORMA', texto,
                         flags=re.IGNORECASE | re.DOTALL)
        if bloco_cnpj:
            cep, municipio, uf = _parse_cep_bloco(bloco_cnpj)
    if not cep and not municipio:
        # layout antigo: sem os blocos-âncora; o 1º 'CEP: … <município> <UF> BRASIL'
        # do texto é o endereço de entrega.
        cep, municipio, uf = _parse_cep_bloco(texto)

    return {
        'id_uc': id_uc, 'razao_social': razao, 'cnpj': cnpj,
        'cep': cep, 'municipio': municipio, 'uf': uf,
    }


# ──────────────────────────────────────────────────────────────────────────────
# 3. ITENS DA FATURA
# ──────────────────────────────────────────────────────────────────────────────
_FIN_KNOWN = [
    ('IR LEI 9430(-)',                     r'IR LEI 9430\(-\)\s*(-?[\d,.]+)'),
    ('CSLL LEI 9430(-)',                   r'CSLL[^\n]*?LEI 9430\(-\)\s*(-?[\d,.]+)'),
    ('COFINS LEI 9430(-)',                 r'COFINS\s*(?:\([^\)]+\))?\s*LEI 9430\(-\)\s*(-?[\d,.]+)'),
    ('PIS/PASEP LEI 9430(-)',              r'PIS/PASEP\s*(?:\([^\)]+\))?\s*LEI 9430\(-\)\s*(-?[\d,.]+)'),
    ('CONTRIB. ILUM. PÚBLICA - MUNICIPAL', r'CONTRIB\.\s*ILUM\.\s*P[ÚU]BLICA\s*-\s*MUNICIPAL\s+(-?[\d,.]+)'),
    ('VALOR ACUM. PROXIMO MES',            r'VALOR ACUM\.\s*PROXIMO MES\s+(-?[\d,.]+)'),
    ('VALOR ACUM. MES PASSADO',            r'VALOR ACUM\.\s*M[ÊE]S PASSADO[^\d]*\d{1,2}/\d{4}\s+(-?[\d,.]+)'),
]

_FIN_TERM = re.compile(
    r'^\s*(TOTAL\b'
    r'|Cliente poder'
    r'|Nota fiscal emitida'
    r'|A EQUATORIAL'
    r'|EQUATORIAL GOIAS'
    r'|TRIBUNAL DE JUSTICA'
    r'|FATURA PERTENCENTE'
    r'|Aproveite'
    r'|Consulte'
    r'|https?:'
    r'|CEP:'
    r'|RODOVIA\b|RUA\b|AVENIDA\b|AV\.|QUADRA\b|ZONA RURAL|PRA[ÇC]A\b)',
    re.IGNORECASE)
_FIN_SKIP = re.compile(
    r'^\s*(M[ÊE]S\s*/\s*ANO\b|MES\s*/\s*ANO\b|TIPOS DE\b|CONSUMO FATURADO)',
    re.IGNORECASE)
_FIN_MED = re.compile(
    r'^(ENERGIA ATIVA|ENERGIA GERA|DEMANDA|UFER|DMCR)\b.*\b'
    r'(PONTA|FORA PONTA|RESERVADO|[ÚU]NICO|INTERMEDI)', re.IGNORECASE)
_FIN_MEDIDOR = re.compile(r'\b\d{7,}-\d\b')
_FIN_PREF_KNOWN = re.compile(
    r'^(IR LEI 9430|CONTRIB\.\s*ILUM|COFINS\b|PIS/PASEP\b|PIS\b|CSLL\b|ICMS\b'
    r'|VALOR ACUM\.\s*M[ÊE]S PASSADO|VALOR ACUM\.\s*PROXIMO)', re.IGNORECASE)
_FIN_HIST = re.compile(
    r'\s+\d+\s+(LIDA|M[ÉE]DIA|M[ÍI]NIMO|ESTIMADA|LEITURA)\b.*$', re.IGNORECASE)
# Créditos/devoluções que às vezes VAZAM para fora da seção ITENS FINANCEIROS
# (ex.: linha 'DEVOLUÇÃO DOBRO -11,11' no meio do bloco de impostos). Linha
# estrita nome+valor; dedup por (nome, valor) contra o que já foi capturado.
_FIN_LEAK = re.compile(
    r'^((?:DEV\.|DEVOLU[ÇC][ÃA]O|CR[ÉE]DITO DE CONSUMO|JUROS DEV\.|ATUAL\. MONET)'
    r'[A-ZÀ-ÿa-z ./()\-]*(?:\d{1,2}/\d{4})?)\s+(-?\d[\d.]*,\d{2})\s*$',
    re.IGNORECASE | re.MULTILINE)


# ── Layout ANTIGO (DANF3E Enel/Equatorial, 2022 até ~mai/2023) ────────────────
# Não existem os marcadores "FORNECIMENTO"/"ITENS FINANCEIROS"; a tabela
# "Itens da Fatura" fica LADO A LADO com a tabela de medição e o pdfplumber
# mescla as duas na mesma linha (às vezes intercalando caractere a caractere).
# Item completo: nome + unidade (kWh/kW/kVArh, minúsculas — distingue da
# grandeza "KWH" da medição) + 8 colunas numéricas. O nome NÃO admite dígitos,
# para não engolir os números da medição que vêm antes na linha.
_ANT_ITEM = re.compile(
    r'([A-ZÀ-Þ(][A-Za-zÀ-ÿ .,/()\-]*?(?:\d{1,2}/\d{1,2})?)\s+(kWh|kW|kVArh|kVar)\s+'
    r'(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+'
    r'([\d.,]+)%\s+(-?[\d.,]+)\s+(-?[\d.,]+)')
# Itens só-valor (CIP, verificação de tensão, juros…): nome + 1º número com 2
# decimais; tolera no fim números residuais da coluna vizinha e/ou um imposto
# mesclado na mesma linha ("… 15,88 COFINS 83,82 5,8225% …"). O nome admite
# tokens de data/parcela ("CRÉDITO DE CONSUMO - 09/2022", "CIP RETROATIVA-
# PARCELADA 1/3", "PARC. DEBITO-PRC - 214/2026 - 1/4"), mas não outros dígitos
# (para não engolir os números da tabela de medição mesclada na mesma linha).
_ANT_FIN_NOME = r'[A-ZÀ-Þ][A-Za-zÀ-ÿ .,/()\-]{2,}?(?:\d{1,6}/\d{1,4}[A-Za-zÀ-ÿ .,/()\-]*?)*'
_ANT_FIN = re.compile(
    rf'({_ANT_FIN_NOME})\s+(-?\d[\d.]*,\d{{2}})(?:\s+-?[\d.,]+%?)*'
    r'(?:\s+(?:PIS(?:/PASEP)?|COFINS|ICMS|CSLL)\b.*)?\s*$')
# Financeiro COM quantidade e preço unitário (6 decimais) além do valor
# ("RELIGAÇÃO NORMAL DISJUNTOR 1,00 11,364000 11,36 …"). Sem este caso, o
# captador só-valor pegava a quantidade (1,00) como valor_r$.
_ANT_FIN_QTD = re.compile(
    rf'({_ANT_FIN_NOME})\s+(\d[\d.]*,\d{{2}})\s+(\d[\d.]*,\d{{6}})\s+(-?\d[\d.]*,\d{{2}})\b')
_ANT_FIN_EXCL = re.compile(r'^\s*(PIS|COFINS|ICMS|CSLL|TOTAL|M[ÊE]S|MES)\b', re.IGNORECASE)

# Quando o nome do item quebra em duas linhas no PDF, o pdfplumber intercala os
# caracteres das duas linhas ("E TE NERGIA … - PARC." = "ENERGIA … - PARC. TE").
# O nome embaralhado tem EXATAMENTE os mesmos caracteres do nome real, então a
# assinatura (multiconjunto de caracteres, sem espaços) identifica o canônico.
# Quando a linha vizinha da MEDIÇÃO também se intercala ("E TE N E - R KW GI H A
# ATIVA…" carrega o "- KWH" da grandeza), sobram caracteres estranhos e a
# assinatura exata falha; nesse caso vale a CONTENÇÃO: todos os caracteres do
# canônico presentes no embaralhado (com sobra limitada) identificam o item.
_ITENS_CANONICOS_ANTIGO = [
    'ENERGIA ATIVA FORNECIDA FP - PARC. TE',
    'ENERGIA ATIVA FORNECIDA HR - PARC. TE',
    'ENERGIA ATIVA FORNECIDA P - PARC. TE',
    'AD. BAND. VERMELHA EN. ATIVA FORN. FP - PARC. TE',
    'AD. BAND. VERMELHA EN. ATIVA FORN. HR - PARC. TE',
    'AD. BAND. VERMELHA EN. ATIVA FORN. P - PARC. TE',
    'AD. BAND. AMARELA EN. ATIVA FORN. FP - PARC. TE',
    'AD. BAND. AMARELA EN. ATIVA FORN. HR - PARC. TE',
    'AD. BAND. AMARELA EN. ATIVA FORN. P - PARC. TE',
    'AD. BAND. VERMELHA EN. ATIVA FORN. FP',
    'AD. BAND. VERMELHA EN. ATIVA FORN. HR',
    'AD. BAND. VERMELHA EN. ATIVA FORN. P',
    'AD. BAND. AMARELA EN. ATIVA FORN. FP',
    'AD. BAND. AMARELA EN. ATIVA FORN. HR',
    'AD. BAND. AMARELA EN. ATIVA FORN. P',
    'ENERGIA ATIVA FORNECIDA FP',
    'ENERGIA ATIVA FORNECIDA HR',
    'ENERGIA ATIVA FORNECIDA P',
    'UFER DEMONSTRATIVO FORA DE PONTA',
    'UFER DEMONSTRATIVO HORÁRIO RESERVADO',
    'UFER DEMONSTRATIVO PONTA',
]


def _assinatura(nome):
    return ''.join(sorted(nome.replace(' ', '')))


_CANON_POR_ASSINATURA = {_assinatura(n): n for n in _ITENS_CANONICOS_ANTIGO}
# mais longos primeiro: entre os que couberem, o mais específico vence
_CANONICOS_POR_TAMANHO = sorted(
    _ITENS_CANONICOS_ANTIGO, key=lambda n: -len(n.replace(' ', '')))


def _canonico_contido(nome):
    """Maior canônico cujos caracteres estão TODOS contidos no nome embaralhado
    (multiconjunto), desde que cubra a maior parte dele. None se nenhum servir.

    Só se aplica a nomes visivelmente intercalados (3+ letras isoladas), para
    nunca reescrever um nome LIMPO que apenas contenha um canônico (ex.:
    'ENERGIA ATIVA FORNECIDA FP - TE' contém 'ENERGIA ATIVA FORNECIDA FP',
    mas é outro item e deve ser preservado).
    """
    if len(re.findall(r'(?<![A-Za-zÀ-ÿ])[A-ZÀ-Þ](?![A-Za-zÀ-ÿ])', nome)) < 3:
        return None
    # O posto (FP/HR/P) costuma sobreviver legível no fim do nome ("… DA P -
    # PARC."). Quando presente, desempata candidatos: resíduos grandes (ex.
    # "FATOR DE POTÊNCIA ÚNICO" da medição) contêm letras que fazem o
    # multiconjunto aceitar o posto errado.
    m_hint = re.search(r'\b(FP|HR|P)\s*-\s*PARC|\b(FP|HR|P)\s*\.?\s*$', nome)
    posto_hint = (m_hint.group(1) or m_hint.group(2)) if m_hint else None
    from collections import Counter
    alvo = Counter(nome.replace(' ', ''))
    total = sum(alvo.values())
    for cand in _CANONICOS_POR_TAMANHO:
        if posto_hint:
            m_cand = re.search(r'\b(FP|HR|P)\b(?=(?:\s*-\s*PARC\. TE)?$)', cand)
            if m_cand and m_cand.group(1) != posto_hint:
                continue
        c = Counter(cand.replace(' ', ''))
        if sum(c.values()) * 2 >= total and not (c - alvo):
            return cand
    return None


def _limpar_nome_antigo(nome):
    nome = nome.strip()
    # rótulos antigos trazem a unidade colada ao nome ("CONSUMO FP - kWh")
    nome = re.sub(r'\s*-\s*k(?:Wh|W|VArh|Var)\s*$', '', nome).strip()
    nome = nome.upper()
    # linha da MEDIÇÃO mesclada antes do item ("ENERGIA GERAÇÃO - KWH
    # RESERVADO UFER FP"): remove grandeza+posto do começo do nome. Inclui
    # "FATOR DE POTÊNCIA ÚNICO": essa grandeza não tem colunas de leitura
    # (linha em branco na tabela de medição), então gruda inteira no nome
    # do item vizinho (ex.: "FATOR DE POTÊNCIA ÚNICO UFER HR" -> "UFER HR").
    nome = re.sub(
        r'^(?:(?:ENERGIA|DEMANDA)\s[A-ZÀ-Ü ÇÃ]*-\s*KWH?|UFER(?:\s+GERA[ÇC][ÃA]O)?|DMCR'
        r'|FATOR DE POT[ÊE]NCIA)\s+'
        r'(?:PONTA|FORA PONTA|RESERVADO|[ÚU]NICO|INTERMEDI[ÁA]RIO)\s+',
        '', nome).strip() or nome
    canon = _CANON_POR_ASSINATURA.get(_assinatura(nome))
    if not canon:
        canon = _canonico_contido(nome)
    return canon or nome


def _financeiro_de_linha(resto, id_fatura):
    """Item financeiro contido em `resto` (linha, ou sobra após o item de
    fornecimento). Devolve o dict do item ou None."""
    resto = _FIN_HIST.sub('', resto).strip()
    if not resto:
        return None
    mq = _ANT_FIN_QTD.search(resto)
    if mq and not _ANT_FIN_EXCL.match(mq.group(1)):
        val = pf(mq.group(4))
        m_unid = re.search(r'-?\s*(kWh|kW|kVArh|kVar)\s*$', mq.group(1).strip())
        if m_unid:
            # Fatura DESCRITIVA: item de fornecimento com só 4 colunas
            # ("CONSUMO - kWh 470,00 0,650560 305,76") — a unidade fica
            # colada ao nome. Sem isto, a quantidade virava valor_r$.
            nome = _limpar_nome_antigo(mq.group(1))
            if nome and val is not None:
                return {'id_fatura': id_fatura, 'item': nome,
                        'tipo': 'FORNECIMENTO', 'unidade': m_unid.group(1),
                        'quantidade': pf(mq.group(2)),
                        'preco_unitario_com_tributos_r$': pf(mq.group(3)),
                        'valor_r$': val, 'pis_cofins': None,
                        'base_calc_icms_r$': None, 'aliquota_icms_r$': None,
                        'icms': None, 'tarifa_unitaria_r$': None}
        nome = mq.group(1).strip().rstrip('-').strip().upper()
        if nome and val is not None:
            return {'id_fatura': id_fatura, 'item': nome,
                    'tipo': 'ITENS FINANCEIROS', 'unidade': None,
                    'quantidade': pf(mq.group(2)),
                    'preco_unitario_com_tributos_r$': pf(mq.group(3)),
                    'valor_r$': val, 'pis_cofins': None,
                    'base_calc_icms_r$': None, 'aliquota_icms_r$': None,
                    'icms': None, 'tarifa_unitaria_r$': None}
    mf = _ANT_FIN.search(resto)
    if mf and not _ANT_FIN_EXCL.match(mf.group(1)):
        nome = mf.group(1).strip().rstrip('-').strip().upper()
        nome = re.sub(r'^FATOR DE POT[ÊE]NCIA\s+[ÚU]NICO\s+', '', nome) or nome
        val = pf(mf.group(2))
        if nome and val is not None:
            return {'id_fatura': id_fatura, 'item': nome,
                    'tipo': 'ITENS FINANCEIROS', 'unidade': None,
                    'quantidade': None,
                    'preco_unitario_com_tributos_r$': None,
                    'valor_r$': val, 'pis_cofins': None,
                    'base_calc_icms_r$': None, 'aliquota_icms_r$': None,
                    'icms': None, 'tarifa_unitaria_r$': None}
    return None


# Itens financeiros que a leitura por seção não alcança: as retenções federais do layout antigo ("IR (1,2%)LEI 9430(-) -186,70", na
# mesma linha da medição) e os itens que continuam na 2ª página, ao lado dos impostos ("MULTA - 08/2024. 1.076,75 ICMS 36395,36 19% …").
_FIN_FORA = re.compile(
    r'(?:(?<=\s)|^)'
    r'((?:IR|CSLL|COFINS|PIS/PASEP)\s*(?:\([^)\n]*\))?\s*LEI 9430\(-\)'
    r'|MULTA\s*-\s*\d{1,2}/\d{4}\.?'
    r'|JUROS MORAT[ÓO]RIA\.?'
    r'|VALOR CORRE[ÇC][ÃA]O IPCA\.?'
    r'|ICMS ENERGIA INJET RET\s+\d{1,2}/\d{2,4}'
    r'|COMPENSA[ÇC][ÃA]O DE DIC(?: MENSAL)?'
    r'|PAGAMENTO A MAIOR\.?'
    r'|BENEF[ÍI]CIO TARIF[ÁA]RIO (?:BRUTO|L[ÍI]QUIDO) SCEE)'
    r'\s*(-?\d[\d.]*,\d{2})(?![\d%])', re.IGNORECASE)


_FIN_NOME_QUEBRADO = re.compile(
    r'^([A-ZÀ-Þ][^\n\d]*?)\s*-[^\S\n]+(\d[\d.]*,\d{2})[^\S\n]+\d{1,3}[^\S\n]+(?:LIDA|M[ÉE]DIA|M[ÍI]NIMO|ESTIMADA|LEITURA)\b[^\n]*\n'
    r'(\d{2}/\d{4})\.?[^\S\n]+(-?\d[\d.]*,\d{2})[^\S\n]*$', re.IGNORECASE | re.MULTILINE)


# A 2ª forma do nome quebrado (fatura 2026100018598, TJGO, 10/2026): o fim da 1ª linha é só o consumo do histórico, e o
# "dias + LIDA/MÉDIA" desse mesmo mês vem na 2ª linha, DEPOIS do valor do item:
#     "JUROS DEV. FAT. A MAIOR - DEVOLUÇÃO DOBRO - 4292,72"
#     "06/2026 -2,34 4292,72 30 MÉDIA"
# Trava a mais: o número da 1ª linha tem de ser o mesmo consumo que reaparece na 2ª (é a mesma linha do histórico).
_FIN_NOME_QUEBRADO_2 = re.compile(
    r'^([A-ZÀ-Þ][^\n\d]*?)\s*-[^\S\n]+(\d[\d.]*,\d{2})[^\S\n]*\n'
    r'(\d{2}/\d{4})\.?[^\S\n]+(-?\d[\d.]*,\d{2})[^\S\n]+(\d[\d.]*,\d{2})[^\S\n]+\d{1,3}[^\S\n]+'
    r'(?:LIDA|M[ÉE]DIA|M[ÍI]NIMO|ESTIMADA|LEITURA)\b[^\n]*$', re.IGNORECASE | re.MULTILINE)


def _nomes_quebrados(texto):
    """(nome, consumo do histórico lido como valor, mês/ano, valor certo) das duas formas de nome quebrado."""
    for m in _FIN_NOME_QUEBRADO.finditer(texto):
        yield m.group(1), pf(m.group(2)), m.group(3), pf(m.group(4))
    for m in _FIN_NOME_QUEBRADO_2.finditer(texto):
        if pf(m.group(2)) is not None and pf(m.group(2)) == pf(m.group(5)):
            yield m.group(1), pf(m.group(2)), m.group(3), pf(m.group(4))


def _nome_fin_fora(nome):
    nome = ' '.join(nome.split()).upper()
    m = re.match(r'(IR|CSLL|COFINS|PIS/PASEP)\b.*LEI 9430', nome)
    return f'{m.group(1)} LEI 9430(-)' if m else nome


def _completar_itens(itens, texto, total, id_fatura):
    """Só quando a soma dos itens não fecha com o total impresso: acrescenta as linhas de `_FIN_FORA` ainda não capturadas, se
    isso aproximar a soma do total. Fatura que já fecha nunca muda."""
    if total is None:
        return itens
    falta = round(total - sum(it.get('valor_r$') or 0 for it in itens), 2)
    if abs(falta) <= 0.02:
        return itens
    novos, vistos = [], set()
    for m in _FIN_FORA.finditer(texto):
        nome, val = _nome_fin_fora(m.group(1)), pf(m.group(2))
        if val is None or (nome, val) in vistos:
            continue
        vistos.add((nome, val))
        if any(it.get('valor_r$') == val and str(it.get('item') or '').endswith(nome) for it in itens):
            continue
        novos.append({'id_fatura': id_fatura, 'item': nome, 'tipo': 'ITENS FINANCEIROS', 'unidade': None, 'quantidade': None,
                      'preco_unitario_com_tributos_r$': None, 'valor_r$': val, 'pis_cofins': None, 'base_calc_icms_r$': None,
                      'aliquota_icms_r$': None, 'icms': None, 'tarifa_unitaria_r$': None})
    if novos and abs(falta - sum(n['valor_r$'] for n in novos)) < abs(falta):
        itens = itens + novos
        falta = round(falta - sum(n['valor_r$'] for n in novos), 2)
    # Nome do item quebrado em duas linhas, com a 1ª na linha do histórico de consumo:
    #     "JUROS DEV. FAT. A MAIOR - CRÉDITO DE CONSUMO - 4563,00 29 LIDA"
    #     "06/2026 -2,34"
    # O 4563,00 é o consumo do histórico (não o valor do item); o valor (-2,34) vem na linha de baixo, depois do mês/ano que
    # completa o nome. Só troca quando isso faz a soma fechar com o total. A 2ª forma (_FIN_NOME_QUEBRADO_2) é a mesma coisa com
    # o "dias + LIDA/MÉDIA" na linha de baixo.
    for nome_bruto, consumo_hist, mes_ano, val in _nomes_quebrados(texto):
        nome = nome_bruto.strip().rstrip('-').strip().upper()
        if consumo_hist is None or val is None:
            continue
        for it in itens:
            if str(it.get('item') or '') == nome and it.get('valor_r$') == consumo_hist and abs(falta + consumo_hist - val) <= 0.02:
                certo = dict(it)
                certo['item'], certo['valor_r$'] = f"{nome} - {mes_ano}", val
                return [certo if x is it else x for x in itens]
    # "CRÉDITO DE … / CONSUMO - 09/2022 102,08 29 MÉDIA": fim do nome do item anterior na linha do histórico; o número não é valor de item
    for it in itens:
        if re.fullmatch(r'CONSUMO\s*-\s*\d{2}/\d{4}', str(it.get('item') or '')) and abs(falta + (it.get('valor_r$') or 0)) <= 0.02:
            return [x for x in itens if x is not it]
    return itens


def _extrair_itens_layout_antigo(texto, id_fatura):
    itens = []
    for mwin in re.finditer(r'Itens da Fatura(.*?)(?:^\s*TOTAL\b|\Z)', texto,
                            re.DOTALL | re.MULTILINE | re.IGNORECASE):
        for linha in mwin.group(1).split('\n'):
            linha = linha.strip()
            if not linha:
                continue
            resto = linha
            m = _ANT_ITEM.search(linha)
            if m:
                itens.append({'id_fatura': id_fatura,
                              'item': _limpar_nome_antigo(m.group(1)),
                              'tipo': 'FORNECIMENTO', 'unidade': m.group(2),
                              'quantidade': pf(m.group(3)),
                              'preco_unitario_com_tributos_r$': pf(m.group(4)),
                              'valor_r$': pf(m.group(5)), 'pis_cofins': pf(m.group(6)),
                              'base_calc_icms_r$': pf(m.group(7)),
                              'aliquota_icms_r$': f"{m.group(8)}%",
                              'icms': pf(m.group(9)), 'tarifa_unitaria_r$': pf(m.group(10))})
                resto = linha[m.end():]
            fin = _financeiro_de_linha(resto, id_fatura)
            if fin:
                itens.append(fin)
    return itens


def extrair_itens_fatura(texto, id_fatura, id_uc=None):
    itens = []

    # Sem o marcador "ITENS FINANCEIROS" (e com "Itens da Fatura"), é o layout
    # antigo — parser próprio, exclusivo (evita capturas duplicadas).
    if (not re.search(r'ITENS FINANCEIROS', texto, re.IGNORECASE)
            and re.search(r'Itens da Fatura', texto, re.IGNORECASE)):
        itens = _extrair_itens_layout_antigo(texto, id_fatura)
        for it in itens:
            it['id_uc'] = id_uc
        return itens

    # Variante de jun–jul/2023 (transição Enel→Equatorial): existe o marcador
    # FORNECIMENTO mas NÃO o "ITENS FINANCEIROS"; a tabela termina no TOTAL.
    tem_marcador_fin = bool(re.search(r'ITENS FINANCEIROS', texto, re.IGNORECASE))
    if tem_marcador_fin:
        bloco = re.search(r'FORNECIMENTO[^\n]*\n(.+?)ITENS FINANCEIROS', texto,
                          re.DOTALL | re.IGNORECASE)
    else:
        bloco = re.search(r'FORNECIMENTO[^\n]*\n(.+?)^\s*TOTAL\b', texto,
                          re.DOTALL | re.IGNORECASE | re.MULTILINE)
    if bloco:
        for linha in bloco.group(1).split('\n'):
            linha = linha.strip()
            if not linha:
                continue
            linha = re.sub(r'\s+DEMANDA(?:\s+GERA[ÇC][ÃA]O)?\s*-\s*kW\s+\d+.*$', '',
                           linha, flags=re.IGNORECASE)
            linha = re.sub(r'\s+(COFINS|PIS/PASEP|ICMS)\s+[\d.,]+\s+[\d.,]+%?\s+[\d.,]+.*$',
                           '', linha, flags=re.IGNORECASE)
            linha = re.sub(r'\s+TIPOS DE.*$', '', linha, flags=re.IGNORECASE)
            linha = re.sub(r'\s+\d+\s+(LIDA|M[ÉE]DIA|M[ÍI]NIMO|ESTIMADA|LEITURA)\b.*$',
                           '', linha, flags=re.IGNORECASE)
            linha = re.sub(r'\s+[\d.,]+\s+\d{2}/\d{2}/\d{4}.*$', '', linha)
            linha = re.sub(r'\s+[\d.,]+\s+\d{4}/\d{2}.*$', '', linha)

            m = re.match(
                r'^(.+?)\s+(kWh|kVArh|kVar|kW)\s+'
                r'(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+'
                r'([\d.,]+)%\s+(-?[\d.,]+)\s+(-?[\d.,]+)(?:\s+.*)?$', linha, re.IGNORECASE)
            if m:
                # linha da MEDIÇÃO mesclada antes do item ("ENERGIA GERAÇÃO -
                # KWH RESERVADO UFER FP kWh …"): remove grandeza+posto do nome
                # (mesmo caso de "FATOR DE POTÊNCIA ÚNICO" tratado em
                # _limpar_nome_antigo).
                nome_item = re.sub(
                    r'^(?:(?:ENERGIA|DEMANDA)\s[A-ZÀ-Ü ÇÃ]*-\s*KWH?|UFER(?:\s+GERA[ÇC][ÃA]O)?|DMCR'
                    r'|FATOR DE POT[ÊE]NCIA)\s+'
                    r'(?:PONTA|FORA PONTA|RESERVADO|[ÚU]NICO|INTERMEDI[ÁA]RIO)\s+',
                    '', m.group(1).strip().upper())
                itens.append({'id_fatura': id_fatura,
                              'item': nome_item, 'tipo': 'FORNECIMENTO',
                              'unidade': m.group(2),
                              'quantidade': pf(m.group(3)), 'preco_unitario_com_tributos_r$': pf(m.group(4)),
                              'valor_r$': pf(m.group(5)), 'pis_cofins': pf(m.group(6)),
                              'base_calc_icms_r$': pf(m.group(7)), 'aliquota_icms_r$': f"{m.group(8)}%",
                              'icms': pf(m.group(9)), 'tarifa_unitaria_r$': pf(m.group(10))})
                continue
            # DEMANDA ISENTO DE ICMS / DEMANDA EXCED. CONTRATADA…: às vezes a
            # alíquota vem como '0' (sem '%') e SEM a coluna de ICMS, restando
            # 7 valores: qtd, preço, valor, pis, base, alíquota, tarifa. Sem
            # este tratamento a tarifa recebia a base (ou o item era perdido).
            m_isento = re.match(
                r'^(DEMANDA[^\d]*?)\s+(kWh|kW|kVar)\s+'
                r'([\d.,]+)\s+([\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+'
                r'([\d.,]+)%?\s+([\d.,]+)(?:\s+.*)?$', linha, re.IGNORECASE)
            if m_isento:
                itens.append({'id_fatura': id_fatura,
                              'item': m_isento.group(1).strip().upper(), 'tipo': 'FORNECIMENTO',
                              'unidade': m_isento.group(2),
                              'quantidade': pf(m_isento.group(3)),
                              'preco_unitario_com_tributos_r$': pf(m_isento.group(4)),
                              'valor_r$': pf(m_isento.group(5)), 'pis_cofins': pf(m_isento.group(6)),
                              'base_calc_icms_r$': pf(m_isento.group(7)),
                              'aliquota_icms_r$': f"{m_isento.group(8)}%",
                              'icms': None, 'tarifa_unitaria_r$': pf(m_isento.group(9))})
                continue
            # "INJEÇÃO SCEE FP - TE - GD II 1 kWh …": o dígito solto depois do nome é marca de nota de rodapé
            m2 = re.match(
                r'^((?:DEMANDA|INJEÇÃO SCEE)[^\d]*?)(?:\s+\d)?\s+(kWh|kW|kVar)\s+'
                r'([\d.,]+)\s+([\d.,]+)\s+(-?[\d.,]+)\s+(-?[\d.,]+)\s+([\d.,]+)(?:\s+.*)?$',
                linha, re.IGNORECASE)
            if m2:
                itens.append({'id_fatura': id_fatura,
                              'item': m2.group(1).strip().upper(), 'tipo': 'FORNECIMENTO',
                              'unidade': m2.group(2),
                              'quantidade': pf(m2.group(3)), 'preco_unitario_com_tributos_r$': pf(m2.group(4)),
                              'valor_r$': pf(m2.group(5)), 'pis_cofins': pf(m2.group(6)),
                              'base_calc_icms_r$': None, 'aliquota_icms_r$': None,
                              'icms': None, 'tarifa_unitaria_r$': pf(m2.group(7))})
                continue
            # "BENEFÍCIO TARIFÁRIO BRUTO SCEE <valor>": item SEM unidade (só
            # nome + 1 valor) que aparece no FIM do bloco FORNECIMENTO, mesmo
            # quando existe a seção ITENS FINANCEIROS (então o fallback
            # genérico abaixo, exclusivo de `not tem_marcador_fin`, não
            # entraria em ação). Tem sempre uma linha irmã de sinal oposto em
            # ITENS FINANCEIROS ("BENEFÍCIO TARIFÁRIO LÍQUIDO SCEE").
            m_benef = re.match(
                r'^(BENEF[ÍI]CIO TARIF[ÁA]RIO\s+.+?)\s+(-?\d[\d.]*,\d{2})\s*$',
                linha, re.IGNORECASE)
            if m_benef:
                itens.append({'id_fatura': id_fatura,
                              'item': m_benef.group(1).strip().upper(), 'tipo': 'FORNECIMENTO',
                              'unidade': None, 'quantidade': None,
                              'preco_unitario_com_tributos_r$': None,
                              'valor_r$': pf(m_benef.group(2)), 'pis_cofins': None,
                              'base_calc_icms_r$': None, 'aliquota_icms_r$': None,
                              'icms': None, 'tarifa_unitaria_r$': None})
                continue
            if not tem_marcador_fin:
                # Sem a seção "ITENS FINANCEIROS", eventuais itens financeiros
                # (créditos, CIP retroativa…) ficam no MESMO bloco da tabela.
                if _FIN_SKIP.match(linha) or _FIN_PREF_KNOWN.match(linha):
                    continue
                fin = _financeiro_de_linha(linha, id_fatura)
                if fin and not _FIN_PREF_KNOWN.match(fin['item']):
                    itens.append(fin)

    for nome, pat in _FIN_KNOWN:
        m = re.search(pat, texto, re.IGNORECASE)
        if m:
            itens.append({'id_fatura': id_fatura, 'item': nome, 'tipo': 'ITENS FINANCEIROS',
                          'unidade': None, 'quantidade': None, 'preco_unitario_com_tributos_r$': None,
                          'valor_r$': pf(m.group(1)), 'pis_cofins': None, 'base_calc_icms_r$': None,
                          'aliquota_icms_r$': None, 'icms': None, 'tarifa_unitaria_r$': None})

    mfin = re.search(r'ITENS FINANCEIROS(.*)$', texto, re.DOTALL | re.IGNORECASE)
    if mfin:
        for raw in mfin.group(1).split('\n'):
            linha = raw.strip()
            if not linha:
                continue
            if _FIN_TERM.match(linha) or _FIN_MED.match(linha) or _FIN_MEDIDOR.search(linha):
                break
            if _FIN_SKIP.match(linha):
                continue
            linha = re.sub(r'\s+TIPOS DE.*$', '', linha, flags=re.IGNORECASE)
            linha = _FIN_HIST.sub('', linha)
            if not linha or _FIN_PREF_KNOWN.match(linha):
                continue
            if not re.match(r'^[A-Za-zÀ-ÿ]', linha):
                continue
            # Itens financeiros que TÊM quantidade (nome + qtd + preço + valor),
            # diferente da maioria (que só tem valor). Sem isto, o captador
            # genérico pegava a quantidade como valor_r$.
            mem = re.match(
                r'^(EMIS\.\s*SEGUNDA VIA|RELIGA[ÇC][ÃA]O PROGRAMADA|DESLIGAMENTO PROGRAMADO)'
                r'\s+([\d.,]+)\s+([\d.,]+)\s+(-?[\d.,]+)',
                linha, re.IGNORECASE) or re.match(      # qualquer serviço: "TAXA VISTORIA UNID. CONSUMIDORA 1,00 27,020000 27,02"
                r'^([A-Za-zÀ-ÿ][^\d]*?)\s+(\d[\d.]*,\d{2})\s+(\d[\d.]*,\d{6})\s+(-?\d[\d.]*,\d{2})\b', linha)
            if mem:
                val_gen = pf(mem.group(4))
                if val_gen is None:
                    continue
                itens.append({'id_fatura': id_fatura, 'item': mem.group(1).strip().upper(),
                              'tipo': 'ITENS FINANCEIROS', 'unidade': None,
                              'quantidade': pf(mem.group(2)),
                              'preco_unitario_com_tributos_r$': pf(mem.group(3)),
                              'valor_r$': val_gen, 'pis_cofins': None, 'base_calc_icms_r$': None,
                              'aliquota_icms_r$': None, 'icms': None, 'tarifa_unitaria_r$': None})
                continue
            mtok = list(re.finditer(r'-?\d[\d.]*,\d{2}\b', linha))
            if not mtok:
                continue
            nome_gen = linha[:mtok[0].start()].strip().rstrip('-').strip().upper()
            val_gen = pf(mtok[0].group(0))
            if not nome_gen or val_gen is None or nome_gen.startswith('TOTAL'):
                continue
            itens.append({'id_fatura': id_fatura, 'item': nome_gen,
                          'tipo': 'ITENS FINANCEIROS', 'unidade': None, 'quantidade': None,
                          'preco_unitario_com_tributos_r$': None,
                          'valor_r$': val_gen, 'pis_cofins': None, 'base_calc_icms_r$': None,
                          'aliquota_icms_r$': None, 'icms': None, 'tarifa_unitaria_r$': None})

    # Créditos/devoluções que vazam para FORA da seção ITENS FINANCEIROS
    # (aparecem no meio do bloco de impostos). Só adiciona o que ainda não foi
    # capturado com o mesmo nome+valor (as vias repetidas caem no dedup).
    capturados = {(it['item'], it['valor_r$']) for it in itens}
    for m in _FIN_LEAK.finditer(texto):
        nome_leak = m.group(1).strip().rstrip('-').strip().upper()
        val_leak = pf(m.group(2))
        if val_leak is None or (nome_leak, val_leak) in capturados:
            continue
        capturados.add((nome_leak, val_leak))
        itens.append({'id_fatura': id_fatura, 'item': nome_leak,
                      'tipo': 'ITENS FINANCEIROS', 'unidade': None, 'quantidade': None,
                      'preco_unitario_com_tributos_r$': None,
                      'valor_r$': val_leak, 'pis_cofins': None, 'base_calc_icms_r$': None,
                      'aliquota_icms_r$': None, 'icms': None, 'tarifa_unitaria_r$': None})
    for it in itens:
        it['id_uc'] = id_uc
    return itens


# ──────────────────────────────────────────────────────────────────────────────
# 4. IMPOSTOS
# ──────────────────────────────────────────────────────────────────────────────
def extrair_impostos(texto, id_fatura):
    impostos = []
    for nome, pat in [
        ('PIS/PASEP', r'PIS/PASEP\s+([\d.,]+)\s+([\d.,]+)%\s+([\d.,]+)'),
        ('ICMS',      r'ICMS\s+([\d.,]+)\s+([\d.,]+)%\s+([\d.,]+)'),
        ('COFINS',    r'COFINS\s+([\d.,]+)\s+([\d.,]+)%\s+([\d.,]+)'),
    ]:
        m = re.search(pat, texto, re.IGNORECASE)
        if m:
            impostos.append({'id_fatura': id_fatura, 'Tributo': nome,
                             'Base (R$)': pf(m.group(1)), 'Aliquota (%)': f"{pf(m.group(2))}%",
                             'Valor (R$)': pf(m.group(3))})
        elif nome == 'ICMS':
            impostos.append({'id_fatura': id_fatura, 'Tributo': 'ICMS',
                             'Base (R$)': None, 'Aliquota (%)': '0%', 'Valor (R$)': 0.0})
    return impostos


# ──────────────────────────────────────────────────────────────────────────────
# 5. MEDIÇÃO
# ──────────────────────────────────────────────────────────────────────────────
# mais longas primeiro; REATIVA e UFER GERAÇÃO só existem no layout antigo
# 'CONSUMO' (sem sufixo) é a grandeza do layout "DESCRITIVA" — fatura simples de
# baixa tensão, ex.: "FATURA UC 10024519241 - DESCRITIVA.pdf" (jan/2022), cuja
# linha de medição é "11767682-9CONSUMO ÚNICO 47840 48310 1,000000 470". Sem
# essa alternativa a fatura saía sem medição nenhuma.
# Fica por ÚLTIMO na alternância e não conflita com a LINHA DE ITEM homônima
# ("CONSUMO - kWh 470,00 0,650560 305,76"), porque todo padrão de medição exige
# um POSTO HORÁRIO logo depois da grandeza — e a linha de item não tem posto.
_GRANDEZA_MED = (r'(ENERGIA REATIVA GERA[ÇC][ÃA]O - KWH|ENERGIA REATIVA - KWH'
                 r'|ENERGIA GERA[ÇC][ÃA]O - KWH|ENERGIA ATIVA - KWH'
                 r'|DEMANDA GERA[ÇC][ÃA]O - KW|DEMANDA - KW'
                 r'|UFER GERA[ÇC][ÃA]O|UFER|DMCR|CONSUMO)')
_POSTO_MED = r'(PONTA|FORA PONTA|RESERVADO|INTERMEDI[ÁA]RIO|[ÚU]NICO)'


# Grade de colunas do bloco de medição, por template: x da CONSTANTE (a única
# coluna sempre impressa) -> x das leituras "Anterior" e "Atual". Medida em
# ~4.400 linhas COMPLETAS do acervo (10.214 faturas). Só é consultada quando a
# própria fatura não tem nenhuma linha completa para servir de âncora.
_GRADE_MEDICAO = {
    ('dir', 330): (225, 284), ('dir', 335): (228, 287), ('dir', 340): (228, 288),
    ('esq', 310): (263, 288), ('esq', 340): (255, 300), ('esq', 415): (308, 369),
    ('esq', 420): (309, 370), ('esq', 445): (316, 384), ('esq', 450): (316, 385),
}
_RE_CONST_MED = re.compile(r'^\d[\d.]*,\d{6}$')
_RE_INT_MED = re.compile(r'^\d+$')
_RE_LINHA_DIR = re.compile(rf'^{_GRANDEZA_MED}\s+{_POSTO_MED}\b', re.IGNORECASE)
_RE_LINHA_ESQ = re.compile(rf'^\d+-?\d*\s*{_GRANDEZA_MED}\s+{_POSTO_MED}\b',
                           re.IGNORECASE)


def _linhas_medicao_com_x(pdf_path):
    """
    Relê o PDF pelas COORDENADAS e devolve, para cada linha do bloco de medição,
    `(layout, [(x, valor)] das leituras, x_da_constante, texto_da_constante)`.
    """
    linhas = []
    with pdfplumber.open(pdf_path) as pdf:
        palavras = []
        for pg in pdf.pages:
            palavras.extend(pg.extract_words())
    agrupadas = {}
    for w in palavras:
        agrupadas.setdefault(round(w['top'] / 3), []).append(w)
    for chave in sorted(agrupadas):
        ws = sorted(agrupadas[chave], key=lambda w: w['x0'])
        # NFC como em `extrair_texto`: sem isso um 'ÚNICO' decomposto (U + acento
        # combinante) não casa com [ÚU]NICO e a linha passaria despercebida.
        txt = unicodedata.normalize('NFC', ' '.join(w['text'] for w in ws))
        if _RE_LINHA_ESQ.match(txt):
            layout = 'esq'
        elif _RE_LINHA_DIR.match(txt):
            layout = 'dir'
        else:
            continue
        const = next((w for w in ws if _RE_CONST_MED.match(w['text'])), None)
        if const is None:
            continue
        # leituras = inteiros puros à esquerda da constante (o medidor, quando
        # fica à esquerda, mora antes de x=60 e não conta).
        leituras = [(w['x0'], int(w['text'])) for w in ws
                    if _RE_INT_MED.match(w['text']) and w['x0'] < const['x0'] - 5
                    and not (layout == 'esq' and w['x0'] < 60)]
        linhas.append((layout, leituras, const['x0'], const['text']))
    return linhas


def _resolver_coluna_leitura(pdf_path, ambiguas):
    """
    Decide, PELAS COORDENADAS, se a leitura solitária de uma linha truncada está
    na coluna "Leitura Anterior" ou "Leitura Atual".

    Por que isso não sai do texto: o `extract_text` do pdfplumber achata a
    linha, então `ENERGIA ATIVA - KWH ÚNICO 000000 50,000000` é idêntica tendo
    faltado a coluna da esquerda ou a da direita. E as duas coisas acontecem de
    verdade no acervo — medido nas 31 faturas com linha truncada:
      • falta a "Atual" (não houve leitura no mês; sobra a do mês passado) — 78 linhas;
      • falta a "Anterior" (medidor novo, sem leitura anterior)             —  6 linhas.
    Chutar sempre a mesma coluna erra um dos dois grupos; foi o que produzia
    linhas impossíveis do tipo "Atual > Anterior com Consumo zero".

    Âncora, em ordem: (1) as linhas COMPLETAS da própria fatura, que mostram
    onde ficam as duas colunas; (2) `_GRADE_MEDICAO`, quando a fatura não tem
    nenhuma linha completa. Sem nenhuma das duas, mantém o padrão (Anterior),
    que é o caso majoritário.
    """
    try:
        linhas = _linhas_medicao_com_x(pdf_path)
    except Exception:
        return                                   # PDF ilegível/escaneado: mantém o padrão
    if not linhas:
        return

    # (1) âncora local: mediana do x da 1ª e da 2ª leitura das linhas completas
    local = {}
    for layout in ('esq', 'dir'):
        pares = [lt for lay, lt, _cx, _ct in linhas if lay == layout and len(lt) >= 2]
        if pares:
            xs_ant = sorted(p[0][0] for p in pares)
            xs_atu = sorted(p[1][0] for p in pares)
            local[layout] = (xs_ant[len(xs_ant) // 2], xs_atu[len(xs_atu) // 2])

    for row, layout, leitura, const_txt in ambiguas:
        alvo = next(((lt, cx) for lay, lt, cx, ct in linhas
                     if lay == layout and ct == const_txt and len(lt) == 1
                     and lt[0][1] == leitura), None)
        if alvo is None:
            continue                             # linha não localizada: mantém o padrão
        leituras, const_x = alvo
        x_leitura = leituras[0][0]
        grade = local.get(layout)
        if grade is None:
            # sem âncora na própria fatura: identifica o template pelo x da
            # constante (o mais próximo, até 8pt de folga).
            candidatos = [(abs(ck - const_x), g)
                          for (lay, ck), g in _GRADE_MEDICAO.items()
                          if lay == layout and abs(ck - const_x) <= 8]
            grade = min(candidatos)[1] if candidatos else None
        if grade is None:
            continue
        x_ant, x_atu = grade
        if abs(x_leitura - x_atu) < abs(x_leitura - x_ant):
            # era a coluna "Atual": a fatura não imprimiu a "Anterior".
            row['Leitura Atual'], row['Leitura Anterior'] = row['Leitura Anterior'], None


def extrair_medicao(texto, id_fatura, pdf_path=None):
    """
    Linhas da aba `medicao`. `pdf_path` é OPCIONAL e só serve para desempatar,
    pelas coordenadas do PDF, a coluna das linhas truncadas (ver
    `_resolver_coluna_leitura`); sem ele o resultado é o mesmo de sempre, com o
    palpite padrão. Chamadas antigas (2 argumentos) seguem funcionando.
    """
    medicao = []
    # linhas truncadas: (row, layout, leitura, texto_da_constante). A coluna
    # dessas leituras não é decidível pelo texto achatado — ver adiante.
    ambiguas = []
    GRANDEZA = _GRANDEZA_MED
    POSTO = _POSTO_MED

    # A 2ª leitura é OPCIONAL: em algumas faturas a coluna "Leitura Anterior"
    # vem vazia no PDF (ex.: DEMANDA GERAÇÃO - KW / FORA PONTA), restando só um
    # número (a Leitura Atual). Sem isso, a linha era perdida.
    #
    # ESPAÇO HORIZONTAL (`H`), nunca `\s`: uma linha de medição ocupa UMA linha
    # do PDF. Com `\s+` (que casa '\n') uma linha TRUNCADA — o PDF não imprime
    # a leitura anterior nem o consumo — completava os grupos que faltavam com
    # os números da linha SEGUINTE, gravando o nº do medidor da linha de baixo
    # como 'Consumo kWh'. Ex. (2024078766455.pdf):
    #     2993839-2 ENERGIA ATIVA - KWH ÚNICO 763377 1,000000
    #     2993839-2 ENERGIA REATIVA - KWH ÚNICO 074647 1,000000
    # capturava Consumo kWh = 2993839. Restringindo a espaço horizontal, a
    # linha truncada simplesmente não casa (nenhuma linha inventada).
    H = r'[^\S\n]'
    # Const Medidor sai SEMPRE com 6 casas decimais (0,048000 / 4,800000 /
    # 1,000000 / ...; confirmado em milhares de linhas reais) — diferente de
    # Consumo kWh, que varia (0 a 4 casas). Exigir essa assinatura aqui (em
    # vez do genérico "[\d.,]+") é o que permite distinguir a constante de uma
    # leitura vizinha quando a coluna de consumo falta (ver pat_d abaixo);
    # sem ela, pat_a/pat_b aceitavam qualquer número ali, inclusive a 2ª
    # leitura, jogando os valores certos nas colunas erradas.
    CONST = r'(\d[\d.]*,\d{6})'
    # SEPARADOR ENTRE O MEDIDOR (à esquerda) E A GRANDEZA: `{H}*`, NÃO `{H}+`.
    # No template usado pela Equatorial/ENEL até meados de 2023 (faturas de
    # baixa tensão, posto ÚNICO) as duas colunas saem ENCOSTADAS no texto do
    # pdfplumber — o PDF não deixa folga entre elas. Casos reais:
    #     12794856-2ENERGIA ATIVA - KWH ÚNICO 00000 00000 1,000000 0
    #     11242277-2ENERGIA ATIVA - KWH ÚNICO 70695 71451 1,000000 756
    # Exigindo pelo menos um espaço, NENHUMA linha de medição dessas faturas
    # casava e a fatura inteira ficava sem medição (~1.000 faturas de 2022 a
    # maio/2023). Tornar o espaço opcional não afeta as faturas que já
    # funcionavam: quando o espaço existe, `\d+-?\d*` continua parando no mesmo
    # ponto (a grandeza começa por letra, nunca por dígito), então a captura é
    # idêntica à de antes.
    SEP = rf'{H}*'
    # FIM DA LINHA DE MEDIÇÃO, para os padrões de linha TRUNCADA (pat_c/pat_d/
    # pat_f/pat_h). Antes era `{H}*$`, o que exigia que a linha acabasse ali.
    # O que esses padrões realmente precisam garantir é outra coisa: que NÃO
    # venha mais um NÚMERO depois (é o número a mais que caracteriza a linha
    # completa, tratada por pat_a/pat_b). Exigir fim de linha era forte demais
    # porque o pdfplumber às vezes cola texto legal da fatura no fim da linha
    # de medição. Casos reais (2022, faturas ENEL/Equatorial de baixa tensão):
    #     1200764-1 ENERGIA ATIVA - KWH ÚNICO 24,000000 CONFORME REN. ANEEL 414/10.
    #     1200507-0 ENERGIA ATIVA - KWH ÚNICO 26936 40,000000 CONFORME REN. ANEEL 414/10.
    # Nesses casos a linha existia, era truncada, e simplesmente não casava com
    # nenhum padrão — a fatura inteira saía sem medição.
    #
    # A exclusividade em relação a pat_a/pat_b é preservada exatamente: uma
    # linha completa tem um número logo após, e o lookahead a rejeita.
    FIM = rf'(?!{H}*[\d.,])'
    pat_a = re.compile(
        rf'^{GRANDEZA}{H}+{POSTO}{H}+(\d+)(?:{H}+(\d+))?{H}+{CONST}{H}+([\d.,]+){H}+(\d+-?\d*)',
        re.IGNORECASE | re.MULTILINE)
    pat_b = re.compile(
        rf'^(\d+-?\d*){SEP}{GRANDEZA}{H}+{POSTO}{H}+(\d+)(?:{H}+(\d+))?{H}+{CONST}{H}+([\d.,]+)',
        re.IGNORECASE | re.MULTILINE)
    # Linha com as DUAS leituras e a constante, mas SEM a coluna de consumo (o
    # PDF não a imprime naquela linha). Antes da constante exigir 6 casas
    # decimais, pat_b "resolvia" esta linha de um jeito errado: lia a leitura
    # atual como se fosse a constante e a constante real como consumo. Caso
    # real: 2022089485668.pdf ("1866645-1 ENERGIA ATIVA - KWH ÚNICO 485427
    # 530341 0,375000") gravava Const Medidor = 530341 (a leitura atual) e
    # Consumo kWh = 0,375 (a constante real).
    pat_d = re.compile(
        rf'^(\d+-?\d*){SEP}{GRANDEZA}{H}+{POSTO}{H}+(\d+){H}+(\d+){H}+{CONST}{FIM}',
        re.IGNORECASE | re.MULTILINE)
    # Linha TRUNCADA: o PDF imprime medidor, grandeza, posto, UMA leitura e a
    # constante, e acaba — a coluna de consumo não existe naquela linha. Ex.:
    #     10586992-9 ENERGIA ATIVA - KWH ÚNICO 80535 1,000000
    # Registra o que a fatura realmente traz (leitura atual, constante, medidor)
    # com 'Consumo kWh' vazio, em vez de descartar a linha inteira. O '$' torna
    # este padrão exclusivo das linhas truncadas: uma linha completa sempre tem
    # mais um número depois da constante e é capturada pelo pat_b.
    pat_c = re.compile(
        rf'^(\d+-?\d*){SEP}{GRANDEZA}{H}+{POSTO}{H}+(\d+){H}+{CONST}{FIM}',
        re.IGNORECASE | re.MULTILINE)
    # Linha SEM nenhuma leitura (faturamento por média/mínimo: não há leitura
    # real do medidor naquele mês — só a constante, fixa, continua impressa).
    # Caso real: 2024012783899.pdf ("10831393-0 ENERGIA ATIVA - KWH ÚNICO
    # 1,000000").
    pat_f = re.compile(
        rf'^(\d+-?\d*){SEP}{GRANDEZA}{H}+{POSTO}{H}+{CONST}{FIM}',
        re.IGNORECASE | re.MULTILINE)
    # Linha totalmente em branco: só medidor/grandeza/posto, sem nenhum
    # número (nem leitura, nem constante, nem consumo). Caso real:
    # 2022036945790.pdf ("12974430-1 ENERGIA GERAÇÃO - KWH RESERVADO").
    pat_h = re.compile(
        rf'^(\d+-?\d*){SEP}{GRANDEZA}{H}+{POSTO}{FIM}',
        re.IGNORECASE | re.MULTILINE)
    # Linha TRUNCADA no layout do pat_a (medidor à DIREITA): o PDF imprime
    # grandeza, posto, UMA leitura, a constante e o medidor — as colunas
    # "Leitura Atual" e "Consumo" não existem naquela linha. Caso real
    # (2024118160906.pdf):
    #     ENERGIA ATIVA - KWH PONTA 086926 0,012000 11556447-1
    #     DEMANDA - KW RESERVADO 011017 0,048000 11556447-1 03/01/2025
    # O pat_a não casa aqui porque exige um número de consumo entre a constante
    # e o medidor. É o espelho do pat_c para o layout de medidor à direita.
    #
    # QUAL coluna é a leitura que sobrou: por padrão a **ANTERIOR**, e o
    # `_resolver_coluna_leitura` confirma pelas coordenadas do PDF. O texto
    # achatado perde a coluna, mas o x não: neste layout as leituras saem em
    # x≈225 (Anterior) e x≈285 (Atual) — medido em 1.090 linhas completas do
    # acervo. Nas 59 linhas truncadas deste layout, as 59 estão em x≈225, ou
    # seja, é a "Leitura Atual" que a fatura não imprimiu. Faz sentido: sem
    # leitura no mês (em 2024118160906.pdf, fatura de demanda contratada, com
    # consumo 0,0000 em NOV e DEZ/24 no próprio histórico) só resta a leitura
    # do mês passado, e por isso o consumo também não é impresso. Gravar esse
    # número como "Leitura Atual" produzia a linha impossível
    # "Atual > Anterior com consumo zero".
    #
    # O medidor é exigido no formato COM hífen (`\d+-\d+`) — é como a Equatorial
    # imprime 100% dos medidores (confirmado em ~68 mil linhas já extraídas:
    # 32117-6, 1849892-2, 10763564-0). Sem essa exigência o padrão poderia ler
    # uma coluna de consumo solta como se fosse o medidor.
    pat_e = re.compile(
        rf'^{GRANDEZA}{H}+{POSTO}{H}+(\d+){H}+{CONST}{H}+(\d+-\d+)(?![\d-])',
        re.IGNORECASE | re.MULTILINE)

    # Dedup APENAS de linhas completamente idênticas: uma mesma grandeza/posto
    # pode aparecer mais de uma vez no mês (variações de leitura) e todas devem
    # ser mantidas; só descartamos capturas duplicadas idênticas (pat_a/pat_b).
    seen = set()
    for m in pat_a.finditer(texto):
        # Com dois inteiros: (anterior, atual). Com apenas um: anterior ausente
        # no PDF -> o número é a Leitura Atual.
        if m.group(4):
            leit_ant = int(m.group(3))
            leit_at = int(m.group(4))
        else:
            leit_ant = None
            leit_at = int(m.group(3))
        gr, po = m.group(1).upper(), m.group(2).upper()
        const, consumo, medidor = pf(m.group(5)), pf(m.group(6)), m.group(7)
        key = (gr, po, leit_ant, leit_at, const, consumo, medidor)
        if key in seen:
            continue
        seen.add(key)
        medicao.append({'id_fatura': id_fatura,
                        'Grandezas': gr, 'Postos horarios': po,
                        'Leitura Anterior': leit_ant, 'Leitura Atual': leit_at,
                        'Const Medidor': const, 'Consumo kWh': consumo,
                        'Medidor': medidor})
    for m in pat_b.finditer(texto):
        # Mesma regra do pat_a: o grupo OPCIONAL é o SEGUNDO número (group 5).
        # Com um só número, ele é a Leitura Atual e a Anterior fica vazia —
        # antes ambas recebiam o mesmo valor, produzindo linhas com
        # 'Leitura Anterior == Leitura Atual' e consumo > 0.
        if m.group(5):
            leit_ant = int(m.group(4))
            leit_at = int(m.group(5))
        else:
            leit_ant = None
            leit_at = int(m.group(4))
        gr, po = m.group(2).upper(), m.group(3).upper()
        const, consumo, medidor = pf(m.group(6)), pf(m.group(7)), m.group(1)
        key = (gr, po, leit_ant, leit_at, const, consumo, medidor)
        if key in seen:
            continue
        seen.add(key)
        medicao.append({'id_fatura': id_fatura,
                        'Grandezas': gr, 'Postos horarios': po,
                        'Leitura Anterior': leit_ant, 'Leitura Atual': leit_at,
                        'Const Medidor': const, 'Consumo kWh': consumo,
                        'Medidor': medidor})
    for m in pat_d.finditer(texto):
        gr, po = m.group(2).upper(), m.group(3).upper()
        medidor = m.group(1)
        leit_ant, leit_at, const = int(m.group(4)), int(m.group(5)), pf(m.group(6))
        key = (gr, po, leit_ant, leit_at, const, None, medidor)
        if key in seen:
            continue
        seen.add(key)
        medicao.append({'id_fatura': id_fatura,
                        'Grandezas': gr, 'Postos horarios': po,
                        'Leitura Anterior': leit_ant, 'Leitura Atual': leit_at,
                        'Const Medidor': const, 'Consumo kWh': None,
                        'Medidor': medidor})
    for m in pat_c.finditer(texto):
        gr, po = m.group(2).upper(), m.group(3).upper()
        medidor = m.group(1)
        # Só entra se aquela grandeza/posto/medidor ainda não veio de uma linha
        # completa (evita duplicar quando a fatura repete o bloco de medição).
        if any(l['Grandezas'] == gr and l['Postos horarios'] == po
               and l['Medidor'] == medidor for l in medicao):
            continue
        linha = {'id_fatura': id_fatura,
                 'Grandezas': gr, 'Postos horarios': po,
                 'Leitura Anterior': int(m.group(4)), 'Leitura Atual': None,
                 'Const Medidor': pf(m.group(5)), 'Consumo kWh': None,
                 'Medidor': medidor}
        medicao.append(linha)
        ambiguas.append((linha, 'esq', int(m.group(4)), m.group(5)))
    for m in pat_e.finditer(texto):
        gr, po = m.group(1).upper(), m.group(2).upper()
        medidor = m.group(5)
        # Mesma proteção do pat_c: só entra se a grandeza/posto/medidor ainda
        # não veio de uma linha completa (o pat_a tem prioridade).
        if any(l['Grandezas'] == gr and l['Postos horarios'] == po
               and l['Medidor'] == medidor for l in medicao):
            continue
        linha = {'id_fatura': id_fatura,
                 'Grandezas': gr, 'Postos horarios': po,
                 'Leitura Anterior': int(m.group(3)), 'Leitura Atual': None,
                 'Const Medidor': pf(m.group(4)), 'Consumo kWh': None,
                 'Medidor': medidor}
        medicao.append(linha)
        ambiguas.append((linha, 'dir', int(m.group(3)), m.group(4)))
    for m in pat_f.finditer(texto):
        gr, po = m.group(2).upper(), m.group(3).upper()
        medidor = m.group(1)
        if any(l['Grandezas'] == gr and l['Postos horarios'] == po
               and l['Medidor'] == medidor for l in medicao):
            continue
        medicao.append({'id_fatura': id_fatura,
                        'Grandezas': gr, 'Postos horarios': po,
                        'Leitura Anterior': None, 'Leitura Atual': None,
                        'Const Medidor': pf(m.group(4)), 'Consumo kWh': None,
                        'Medidor': medidor})
    for m in pat_h.finditer(texto):
        gr, po = m.group(2).upper(), m.group(3).upper()
        medidor = m.group(1)
        if any(l['Grandezas'] == gr and l['Postos horarios'] == po
               and l['Medidor'] == medidor for l in medicao):
            continue
        medicao.append({'id_fatura': id_fatura,
                        'Grandezas': gr, 'Postos horarios': po,
                        'Leitura Anterior': None, 'Leitura Atual': None,
                        'Const Medidor': None, 'Consumo kWh': None,
                        'Medidor': medidor})

    # Fatura que ficaria SEM NENHUMA linha de medição: a única linha da tabela não traz leitura alguma, só a constante e o
    # consumo ("1709562-0 ENERGIA ATIVA - KWH ÚNICO 0,180000 174": faturamento sem leitura). Só entra quando nada mais casou,
    # para não acrescentar linhas a faturas que já têm medição.
    if not medicao:
        pat_g = re.compile(rf'^(\d+-?\d*){SEP}{GRANDEZA}{H}+{POSTO}{H}+{CONST}{H}+(\d[\d.]*(?:,\d+)?){H}*$', re.IGNORECASE | re.MULTILINE)
        for m in pat_g.finditer(texto):
            gr, po, medidor = m.group(2).upper(), m.group(3).upper(), m.group(1)
            if any(l['Grandezas'] == gr and l['Postos horarios'] == po and l['Medidor'] == medidor for l in medicao):
                continue
            medicao.append({'id_fatura': id_fatura, 'Grandezas': gr, 'Postos horarios': po,
                            'Leitura Anterior': None, 'Leitura Atual': None,
                            'Const Medidor': pf(m.group(4)), 'Consumo kWh': pf(m.group(5)), 'Medidor': medidor})

    # Linha truncada: só o PDF (coordenadas) diz em qual coluna a leitura está.
    if pdf_path and ambiguas:
        _resolver_coluna_leitura(pdf_path, ambiguas)

    # Coluna que o PDF não imprimiu (leitura, constante ou consumo faltando)
    # vira "0", nunca fica nula.
    for row in medicao:
        for campo, zero in (('Leitura Anterior', 0), ('Leitura Atual', 0),
                            ('Const Medidor', 0.0), ('Consumo kWh', 0.0)):
            if row[campo] is None:
                row[campo] = zero
    return medicao


# ──────────────────────────────────────────────────────────────────────────────
# API pública
# ──────────────────────────────────────────────────────────────────────────────
def carimbar_id_uc_competencia(resultado, id_uc, competencia):
    """
    Aplica id_uc e competencia a TODAS as abas (competencia exceto em
    'unidade_consumidora'), para que todas as linhas de uma fatura tenham os
    mesmos valores.
    """
    cli = resultado.get('unidade_consumidora')
    if isinstance(cli, dict):
        cli['id_uc'] = id_uc
    fat = resultado.get('fatura')
    if isinstance(fat, dict):
        fat['id_uc'] = id_uc
    for aba in ('itens_fatura', 'impostos', 'medicao'):
        for row in resultado.get(aba, []):
            row['id_uc'] = id_uc
            row['competencia'] = competencia


def _distribuir_tributos_layout_antigo(resultado, id_fatura):
    """
    No layout ANTIGO/descritivo (poucas faturas 2022) os itens de fornecimento
    saem com só 4 colunas ("CONSUMO - kWh 470,00 0,650560 305,76"): a fatura NÃO
    imprime o PIS/COFINS por item — só o total no quadro de tributos. Diferente
    do "Modelo 6" da CHESP, aqui o tributo já está EMBUTIDO no preço dos itens
    (valor_total = soma dos itens), então NÃO se acrescenta uma linha (isso
    inflaria o total); em vez disso o PIS+COFINS é distribuído na coluna
    `pis_cofins` dos itens de fornecimento, proporcional ao valor de cada um —
    que é exatamente como a alíquota (uniforme) incide sobre a base. O resto de
    arredondamento fica no item de maior valor. Só dispara quando a fatura tem
    fornecimento mas NENHUM tributo por item (layout moderno já vem itemizado).
    """
    itens = resultado.get('itens_fatura') or []
    forn = [it for it in itens
            if it.get('tipo') == 'FORNECIMENTO' and (it.get('valor_r$') or 0) > 0]
    soma_tributo_itens = sum((it.get('pis_cofins') or 0) + (it.get('icms') or 0)
                             for it in itens)
    if not forn or abs(soma_tributo_itens) > 0.005:
        return
    pis_cofins = round(sum((imp.get('Valor (R$)') or 0)
                           for imp in resultado.get('impostos', [])
                           if str(imp.get('Tributo') or '').upper()
                           in ('PIS/PASEP', 'COFINS')), 2)
    if pis_cofins <= 0.005:
        return
    base = sum(it['valor_r$'] for it in forn)
    if base <= 0:
        return
    acum = 0.0
    maior = max(forn, key=lambda it: it['valor_r$'])
    for it in forn:
        if it is maior:
            continue
        p = round(pis_cofins * it['valor_r$'] / base, 2)
        it['pis_cofins'] = p
        acum += p
    maior['pis_cofins'] = round(pis_cofins - acum, 2)


def _montar_resultado(txt, pdf_path, numero_forcado=None, usou_ocr=False):
    fat = extrair_fatura(txt, pdf_path, numero_forcado)
    fat['extraido_por_ocr'] = bool(usou_ocr)
    cli = extrair_cliente(txt)
    fid = fat['id_fatura']
    # id_uc final: quando ausente, usa 'NULO_<id_fatura>' (não deixa vazio).
    id_uc = fat.get('id_uc') or f"NULO_{fid}"
    medicao = extrair_medicao(txt, fid, pdf_path)
    # Layout 2022 com o texto das duas tabelas intercalado: reextrai a medição
    # só da coluna da esquerda e fica com o que rendeu MAIS linhas. Só em PDF
    # de fatura única (num PDF mesclado o recorte misturaria as faturas).
    if numero_forcado is None and pdf_path and _RE_TEXTO_EMBARALHADO.search(txt):
        try:
            alternativa = extrair_medicao(extrair_texto_recortado(pdf_path), fid, pdf_path)
        except Exception:  # noqa: BLE001 — recorte é só um reforço
            alternativa = []
        if len(alternativa) > len(medicao):
            medicao = alternativa
    resultado = {
        'fatura':               fat,
        'unidade_consumidora':  cli,
        'itens_fatura': _completar_itens(extrair_itens_fatura(txt, fid, id_uc), txt, pf(fat.get('valor_total_r$')) if isinstance(fat.get('valor_total_r$'), str) else fat.get('valor_total_r$'), fid),
        'impostos':     extrair_impostos(txt, fid),
        'medicao':      medicao,
    }
    _distribuir_tributos_layout_antigo(resultado, fid)
    carimbar_id_uc_competencia(resultado, id_uc, fat.get('competencia'))
    from . import correcoes
    correcoes.aplicar(resultado)
    return resultado


def _soma_nao_fecha(resultado, tolerancia=1.0):
    """A soma dos itens (sem os demonstrativos, que não compõem o total) difere do total impresso em mais que `tolerancia`?
    1,00 é a tolerância da conferência (regra ITENS_NAO_FECHAM)."""
    total = (resultado.get('fatura') or {}).get('valor_total_r$')
    if not isinstance(total, (int, float)):
        return False
    soma = sum(it.get('valor_r$') or 0 for it in resultado.get('itens_fatura') or []
               if not re.search('DEMO', str(it.get('item') or ''), re.IGNORECASE))
    return abs(soma - total) > tolerancia


def _montar_com_reforco(txt, pdf_path, usou_ocr):
    """`_montar_resultado` e, SÓ quando a soma dos itens não fecha com o total, uma segunda leitura com o texto da área visível
    das páginas (ver `extrair_texto_visivel`), aceita apenas se com ela a soma fechar. Fatura que já fecha nunca muda."""
    resultado = _montar_resultado(txt, pdf_path, usou_ocr=usou_ocr)
    if usou_ocr or not _soma_nao_fecha(resultado):
        return resultado
    try:
        visivel = extrair_texto_visivel(pdf_path)
    except Exception:  # noqa: BLE001 — a releitura é só um reforço
        visivel = None
    if visivel and visivel != txt:
        alternativa = _montar_resultado(visivel, pdf_path, usou_ocr=usou_ocr)
        if (not _soma_nao_fecha(alternativa, 0.02)
                and alternativa['fatura'].get('id_fatura') == resultado['fatura'].get('id_fatura')
                and alternativa['fatura'].get('valor_total_r$') == resultado['fatura'].get('valor_total_r$')):
            return alternativa
    return resultado


def processar_pdf(pdf_path):
    """Processa um único PDF da Equatorial e devolve as linhas de cada aba."""
    txt, usou_ocr = extrair_texto_info(pdf_path)
    return _montar_com_reforco(txt, pdf_path, usou_ocr)


# Número de fatura (13 dígitos iniciando pelo ano) fora de códigos maiores.
_RE_NUM_13 = re.compile(r'(?<![\d.])(20\d{11})(?![\d.])')
_RE_INICIO_DANF3E = re.compile(r'DOCUMENTO AUXILIAR DA NOTA FISCAL DE ENERGIA',
                               re.IGNORECASE)


def processar_pdf_multi(pdf_path):
    """
    Processa um PDF que pode conter VÁRIAS faturas mescladas (ex.: arquivos
    unidos com PDFsam). Devolve uma lista de resultados — um por fatura.

    Detecção: 2+ números de fatura distintos no texto. A divisão é pela âncora
    'DOCUMENTO AUXILIAR DA NOTA FISCAL…' (início de cada DANF3E); segmentos sem
    número próprio (página do caixa/canhoto) são anexados ao segmento anterior.
    Vias repetidas da mesma fatura são deduplicadas (fica o segmento maior).
    """
    txt, usou_ocr = extrair_texto_info(pdf_path)
    numeros = set(_RE_NUM_13.findall(txt))
    if len(numeros) <= 1:
        return [_montar_com_reforco(txt, pdf_path, usou_ocr)]
    inicios = [m.start() for m in _RE_INICIO_DANF3E.finditer(txt)]
    if len(inicios) <= 1:
        return [_montar_com_reforco(txt, pdf_path, usou_ocr)]

    cortes = inicios + [len(txt)]
    segmentos: list[tuple[str, str]] = []          # (numero_fatura, texto)
    for a, b in zip(cortes, cortes[1:]):
        seg = txt[a:b]
        nums = _RE_NUM_13.findall(seg)
        if nums:
            # o número do canhoto fica ao FIM do segmento (o último é o da fatura)
            segmentos.append((nums[-1], seg))
        elif segmentos:
            n, s = segmentos[-1]
            segmentos[-1] = (n, s + seg)
    por_numero: dict[str, str] = {}
    for n, seg in segmentos:
        if n not in por_numero or len(seg) > len(por_numero[n]):
            por_numero[n] = seg
    return [_montar_resultado(seg, pdf_path, numero_forcado=n, usou_ocr=usou_ocr)
            for n, seg in por_numero.items()]
