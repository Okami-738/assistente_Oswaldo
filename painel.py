"""Painel do Oswaldo (PySide6), no estilo do Tomo, com destaque amarelo claro."""
import json
import os
import threading

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QInputDialog,
                               QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QScrollArea,
                               QSystemTrayIcon, QTabWidget, QTextEdit, QVBoxLayout, QWidget)

import estado
from config import MEU_USUARIO_ID, carregar_programas

ARQ_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config", "painel.json")
AMARELO = "#fde68a"
AZUL, VERDE, ROSA, LARANJA, LILAS = "#93c5fd", "#86efac", "#f9a8d4", "#fdba74", "#c4b5fd"

QSS = f"""
QWidget {{ background:#121214; color:#f2f2f5; font:13px "Segoe UI"; }}
QFrame#lateral, QFrame#lateral QWidget {{ background:#1a1a1e; }}
QLabel#titulo {{ font-size:18px; font-weight:bold; color:{AMARELO}; }}
QPushButton {{ background:#1e1e22; border:1px solid #2c2c33; border-radius:8px; padding:8px 12px; }}
QFrame#lateral QPushButton {{ background:#26262c; }}
QPushButton:hover {{ background:#23222a; border-color:{AMARELO}; }}
QPushButton#primario, QFrame#lateral QPushButton#primario {{ background:{AMARELO}; color:#1a1a1e; border:none; font-weight:bold; }}
QLineEdit, QTextEdit {{ background:#161619; border:1px solid #2c2c33; border-radius:8px; padding:6px;
    selection-background-color:{AMARELO}; selection-color:#1a1a1e; }}
QLineEdit:focus {{ border-color:{AMARELO}; }}
QTabWidget::pane {{ border:none; }}
QScrollBar:vertical {{ background:transparent; width:8px; }}
QScrollBar::handle:vertical {{ background:#34343c; border-radius:4px; min-height:30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height:0; background:none; }}
QTabBar::tab {{ padding:8px 16px; color:#9a9aa4; border-bottom:2px solid transparent; }}
QTabBar::tab:selected {{ color:{AMARELO}; border-bottom-color:{AMARELO}; }}
"""


def ler_config():
    try:
        with open(ARQ_CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def discord_ligado():
    return ler_config().get("discord", True)


class Ponte(QObject):
    """Leva o que vem de outras threads para a interface."""
    mensagem = Signal(str, str)
    andamento = Signal(str)


def botao(texto, acao, primario=False):
    b = QPushButton(texto)
    b.setCursor(Qt.PointingHandCursor)
    if primario:
        b.setObjectName("primario")
    b.clicked.connect(lambda _=False: acao())
    return b


def cartao(icone_txt, nome, detalhe, cor, acao, altura=118):
    """Botão grande: ícone, nome e uma linha do que faz, com a cor da categoria."""
    b = botao("", acao)
    b.setMinimumSize(170, altura)
    b.setAccessibleName(nome)
    b.setStyleSheet(f"QPushButton {{ border-top:4px solid {cor}; border-radius:12px; }}"
                    f"QPushButton:hover {{ border-color:{cor}; background:#26252e; }}")
    col = QVBoxLayout(b)
    col.setAlignment(Qt.AlignCenter)
    for texto, estilo in ((icone_txt, "font-size:34px"), (nome, "font-size:16px; font-weight:bold"),
                          (detalhe, "font-size:12px; color:#9a9aa4")):
        if texto:
            rotulo = QLabel(texto)
            rotulo.setAlignment(Qt.AlignCenter)
            rotulo.setWordWrap(True)
            rotulo.setStyleSheet(f"background:transparent; {estilo};")
            rotulo.setAttribute(Qt.WA_TransparentForMouseEvents)
            col.addWidget(rotulo)
    return b


class Escolha(QDialog):
    """Pop-up grande com uma opção por cartão. Esc fecha sem fazer nada."""

    def __init__(self, pai, titulo, opcoes):
        super().__init__(pai)
        self.setWindowTitle(titulo)
        self.escolhida = None
        col = QVBoxLayout(self)
        col.setContentsMargins(28, 24, 28, 24)
        col.setSpacing(16)
        cabecalho = QLabel(titulo)
        cabecalho.setStyleSheet(f"font-size:24px; font-weight:bold; color:{AMARELO};")
        cabecalho.setAlignment(Qt.AlignCenter)
        col.addWidget(cabecalho)
        linha = QHBoxLayout()
        linha.setSpacing(16)
        for icone_txt, nome, detalhe, cor, acao in opcoes:
            b = cartao(icone_txt, nome, detalhe, cor, lambda a=acao: self.escolher(a), 190)
            b.setMinimumWidth(230)
            linha.addWidget(b)
        col.addLayout(linha)
        col.addWidget(botao("Voltar", self.reject))

    def escolher(self, acao):
        self.escolhida = acao
        self.accept()


def pagina(secoes, colunas=4):
    """Seções com título e cartões em grade."""
    corpo = QWidget()
    col = QVBoxLayout(corpo)
    col.setAlignment(Qt.AlignTop)
    for titulo, itens in secoes:
        rotulo = QLabel(titulo)
        rotulo.setStyleSheet("font-size:15px; font-weight:bold; margin-top:8px;")
        col.addWidget(rotulo)
        g = QGridLayout()
        g.setSpacing(10)
        for i in range(colunas):
            g.setColumnStretch(i, 1)
        for i, b in enumerate(itens):
            g.addWidget(b, i // colunas, i % colunas)
        col.addLayout(g)
    rolagem = QScrollArea()
    rolagem.setWidgetResizable(True)
    rolagem.setFrameShape(QFrame.NoFrame)
    rolagem.setWidget(corpo)
    return rolagem


class Painel(QWidget):
    def __init__(self, ao_falar):
        super().__init__()
        self.setWindowTitle("Oswaldo")
        self.resize(1180, 700)
        self.ponte = Ponte()
        self.ponte.mensagem.connect(self.escrever)
        estado.PAINEL = lambda texto: self.ponte.mensagem.emit("Oswaldo", str(texto))
        estado.PAINEL_ANDAMENTO = self.ponte.andamento.emit

        abas = QTabWidget()
        f = self.ferramenta
        c = cartao
        abas.addTab(pagina([
            ("Casa e dia", [
                c("💡", "Luz do quarto", "Acende ou apaga", AZUL, lambda: f("controlar_luz", acao="alternar")),
                c("⛅", "Previsão", "Hoje ou amanhã", AZUL, self.previsao),
                c("⏰", "Lembrete", "O quê e quando", AZUL,
                  lambda: self.perguntar("O quê e quando?", "criar_lembrete", "conteudo"))]),
            ("Mídia e tela", [
                c("🎵", "Música", "Tocar no Spotify", ROSA,
                  lambda: self.perguntar("Qual música?", "tocar_spotify", "musica")),
                c("▶️", "YouTube", "Abrir um link", ROSA,
                  lambda: self.perguntar("Link do vídeo:", "assistir_youtube", "url")),
                c("📸", "Print", "Copia a tela", ROSA, self.print_tela)]),
            ("Computador", [
                c("⚡", "Modo de energia", "Economia ou desempenho", LARANJA, self.energia),
                c("📊", "Status do PC", "Como ele está", LARANJA, lambda: f("status_pc")),
                c("🗔", "Abertos", "Programas em execução", LARANJA, lambda: f("listar_programas_abertos")),
                c("⏻", "Desligar", "Ou cancelar o desligamento", "#f87171", self.desligar)]),
        ]), "Início")

        programas = []
        for nome in sorted(carregar_programas()):
            b = c(nome[:1].upper(), nome.title(), "", VERDE, lambda n=nome: f("abrir_programa", nome=n), 110)
            b.setToolTip("Clique abre; botão direito fecha")
            b.setContextMenuPolicy(Qt.CustomContextMenu)
            b.customContextMenuRequested.connect(lambda _, n=nome: f("fechar_programa", nome=n))
            programas.append(b)
        abas.addTab(pagina([("Clique abre, botão direito fecha", programas)]), "Programas")

        abas.addTab(pagina([("O que fazer com o texto copiado", [
            c("🌐", "Traduzir", "", LILAS, lambda: f("traduzir_clipboard")),
            c("📝", "Resumir", "", LILAS, lambda: f("processar_clipboard", acao="resumir")),
            c("✅", "Corrigir", "Copia o texto corrigido", LILAS, lambda: f("processar_clipboard", acao="corrigir")),
            c("❓", "Explicar", "", LILAS, lambda: f("processar_clipboard", acao="explicar"))])], 2),
            "Área de transferência")

        abas.addTab(pagina([
            ("Objetivo", [
                c("🎯", "Novo objetivo", "O Oswaldo faz no PC", AMARELO,
                  lambda: self.pedir_ia("Qual o objetivo?", "objetivo {}")),
                c("■", "Parar objetivo", "", "#f87171", lambda: self.conversar("cancelar objetivo"))]),
            ("Monitorar tela", [
                c("👁️", "Monitorar", "Avisa quando acontecer", AMARELO,
                  lambda: self.perguntar("Avisar quando o quê?", "monitorar_tela", "objetivo")),
                c("✖", "Parar", "", "#f87171", lambda: f("cancelar_monitoramento"))]),
        ], 2), "Automação")

        lateral = QFrame()
        lateral.setObjectName("lateral")
        lateral.setFixedWidth(360)
        col = QVBoxLayout(lateral)
        titulo = QLabel("Oswaldo")
        titulo.setObjectName("titulo")
        usa_discord = QCheckBox("Discord (vale ao reiniciar)")
        usa_discord.setChecked(discord_ligado())
        usa_discord.toggled.connect(self.salvar_discord)
        self.conversa = QTextEdit(readOnly=True)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.ponte.andamento.connect(self.status.setText)
        self.entrada = QLineEdit(placeholderText="Digite para o Oswaldo...")
        self.entrada.returnPressed.connect(self.enviar)
        linha = QHBoxLayout()
        linha.addWidget(botao("🎤 Falar", ao_falar))
        linha.addWidget(botao("Enviar", self.enviar, True))
        autorizar = QHBoxLayout()
        autorizar.addWidget(botao("Autorizar", lambda: self.responder(True)))
        autorizar.addWidget(botao("Recusar", lambda: self.responder(False)))
        for w in (titulo, usa_discord, self.conversa, self.status, self.entrada):
            col.addWidget(w)
        col.addLayout(linha)
        col.addLayout(autorizar)

        raiz = QHBoxLayout(self)
        raiz.setContentsMargins(0, 0, 0, 0)
        raiz.addWidget(abas, 1)
        raiz.addWidget(lateral)

    def escrever(self, quem, texto):
        self.conversa.append(f"{quem}: {texto.replace('**', '').replace('`', '')}\n")

    def em_segundo_plano(self, funcao):
        def rodar():
            try:
                resposta = funcao()
            except Exception as e:
                resposta = f"⚠️ Erro: {e}"
            if resposta:
                self.ponte.mensagem.emit("Oswaldo", str(resposta))
        threading.Thread(target=rodar, daemon=True).start()

    def ferramenta(self, nome, **args):
        """Chama a função direto, sem passar pela IA."""
        from acoes.cerebro import _executar_ferramenta
        self.em_segundo_plano(lambda: _executar_ferramenta(nome, args, MEU_USUARIO_ID, "Okami / Gustavo"))

    def conversar(self, texto):
        from acoes.cerebro import responder_ia
        self.escrever("Você", texto)
        self.em_segundo_plano(lambda: responder_ia(texto, sessao="painel"))

    def enviar(self):
        texto = self.entrada.text().strip()
        if texto:
            self.entrada.clear()
            self.conversar(texto)

    def perguntar(self, pergunta, nome, argumento):
        texto, ok = QInputDialog.getText(self, "Oswaldo", pergunta)
        if ok and texto.strip():
            self.ferramenta(nome, **{argumento: texto.strip()})

    def pedir_ia(self, pergunta, molde):
        texto, ok = QInputDialog.getText(self, "Oswaldo", pergunta)
        if ok and texto.strip():
            self.conversar(molde.format(texto.strip()))

    def escolher(self, titulo, opcoes):
        janela = Escolha(self, titulo, opcoes)
        if janela.exec() == QDialog.Accepted:
            janela.escolhida()

    def previsao(self):
        f = self.ferramenta
        self.escolher("Previsão de qual dia?", [
            ("☀️", "Hoje", "", AMARELO, lambda: f("previsao_tempo")),
            ("🌙", "Amanhã", "", AZUL, lambda: f("previsao_tempo", amanha=True))])

    def energia(self):
        f = self.ferramenta
        self.escolher("Modo de energia", [
            ("🔋", "Economia", "Gasta menos", VERDE, lambda: f("alterar_modo_energia", modo="economia")),
            ("⚡", "Desempenho máximo", "Mais força", LARANJA,
             lambda: f("alterar_modo_energia", modo="desempenho"))])

    def desligar(self):
        f = self.ferramenta
        self.escolher("Desligamento", [
            ("⏻", "Desligar o PC", "Inicia o desligamento", "#f87171", lambda: f("desligar_pc")),
            ("✋", "Cancelar", "Cancela um desligamento", VERDE, lambda: f("cancelar_desligamento"))])

    def print_tela(self):
        """Print local (não depende do Discord): vai para a área de transferência."""
        QApplication.clipboard().setPixmap(self.screen().grabWindow(0))
        self.escrever("Oswaldo", "Print copiado para a área de transferência.")

    def responder(self, aceitou):
        houve, texto = estado.responder_autorizacao(aceitou)
        self.escrever("Oswaldo", texto or ("Respondido." if houve else "Nada pendente."))

    def salvar_discord(self, ligado):
        with open(ARQ_CONFIG, "w", encoding="utf-8") as arq:
            json.dump({**ler_config(), "discord": ligado}, arq)

    def closeEvent(self, evento):
        evento.ignore()
        self.hide()   # continua na bandeja


def icone():
    imagem = QPixmap(64, 64)
    imagem.fill(Qt.transparent)
    p = QPainter(imagem)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(AMARELO))
    p.drawRoundedRect(4, 4, 56, 56, 14, 14)
    p.setPen(QColor("#1a1a1e"))
    fonte = p.font()
    fonte.setPixelSize(36)
    fonte.setBold(True)
    p.setFont(fonte)
    p.drawText(imagem.rect(), Qt.AlignCenter, "O")
    p.end()
    return QIcon(imagem)


def iniciar_painel(ao_falar):
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(QSS)
    app.setWindowIcon(icone())
    janela = Painel(ao_falar)
    bandeja = QSystemTrayIcon(icone(), app)
    menu = QMenu()
    menu.addAction("Abrir painel", janela.showNormal)
    menu.addAction("Sair", app.quit)
    bandeja.setContextMenu(menu)
    bandeja.activated.connect(
        lambda motivo: motivo == QSystemTrayIcon.Trigger and (janela.showNormal(), janela.activateWindow()))
    bandeja.show()
    janela.show()
    app.exec()
    os._exit(0)
