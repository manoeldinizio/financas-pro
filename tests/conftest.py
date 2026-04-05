"""
Pytest configuration and fixtures for FinançasPro test suite.

Provides:
- Flask test app with in-memory SQLite database
- Database fixtures with schema creation
- Sample data fixtures (users, categories, accounts, transactions)
- Helper functions for testing

BUG FIXES (v53-stable):
- senha_tokens: coluna 'expiracao' renomeada para 'expira_em' (consistência com auth.py)
- configuracoes: adicionada coluna 'tema_cor' (consistência com app.py context_processor)
- Adicionadas tabelas pagamentos_fatura, transferencias, implantacao_inicial para testes de integração
- FIX: Adicionadas tabelas recorrentes_execucoes, orcamentos, patrimonio, patrimonio_snapshots,
  envelopes, envelope_alocacoes, notificacoes, importacoes, extrato_itens, regras_categorizacao,
  score_historico, push_subscriptions para completude do schema de testes
- FIX: Fixture db agora limpa todas as tabelas corretamente
"""

import pytest
import sqlite3
import tempfile
from datetime import datetime, date
from werkzeug.security import generate_password_hash

# Mock sys.path to avoid import errors during testing
import sys
import os
_test_root = os.path.dirname(os.path.abspath(__file__))
_project_root = os.path.dirname(_test_root)


@pytest.fixture(scope="session")
def app():
    """Create Flask app instance with test configuration."""
    # Mock necessary modules that may not be available in test environment
    sys.modules["blueprints"] = type(sys)("blueprints")
    sys.modules["blueprints.app_logger"] = type(sys)("blueprints.app_logger")

    # Create minimal Flask app for testing
    from flask import Flask
    from flask_login import LoginManager

    app = Flask(__name__)
    app.config.update({
        "TESTING": True,
        "SECRET_KEY": "test-secret-key",
        "WTF_CSRF_ENABLED": False,
        "DATABASE": ":memory:",
    })

    # Setup login manager
    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"

    @login_manager.user_loader
    def load_user(user_id):
        from models import User
        conn = get_test_db()
        row = conn.execute(
            "SELECT id, nome, email, is_admin, ativo, casa_id FROM usuarios WHERE id = ?",
            (user_id,)
        ).fetchone()
        if row:
            return User(
                id=row[0],
                nome=row[1],
                email=row[2],
                is_admin=bool(row[3]),
                ativo=bool(row[4]),
                casa_id=row[5]
            )
        return None

    # Register minimal blueprints for testing
    from flask import Blueprint, render_template, redirect, url_for, request, flash

    auth_bp = Blueprint("auth", __name__)
    @auth_bp.route("/login", methods=["GET", "POST"])
    def login():
        from flask import get_flashed_messages
        if request.method == "POST":
            from flask_login import login_user
            from models import User
            email = request.form.get("email")
            senha = request.form.get("senha")

            conn = get_test_db()
            row = conn.execute(
                "SELECT id, nome, email, senha, is_admin, ativo, casa_id FROM usuarios WHERE email = ?",
                (email,)
            ).fetchone()

            if row:
                from werkzeug.security import check_password_hash
                if check_password_hash(row[3], senha):
                    if not row[5]:  # ativo
                        flash("Conta desativada.", "error")
                        return redirect(url_for("auth.login"))
                    user = User(row[0], row[1], row[2], bool(row[4]), bool(row[5]), row[6])
                    login_user(user)
                    return redirect(url_for("dashboard.dashboard"))

            flash("Credenciais inválidas.", "error")
            return redirect(url_for("auth.login"))
        msgs = get_flashed_messages(with_categories=True)
        msg_html = ''.join(f'<p class="{cat}">{m}</p>' for cat, m in msgs)
        return f"<html><body><h1>Login</h1>{msg_html}</body></html>"

    @auth_bp.route("/logout", methods=["POST", "GET"])
    def logout():
        from flask_login import logout_user
        logout_user()
        return redirect(url_for("auth.login"))

    @auth_bp.route("/registrar", methods=["GET", "POST"])
    def registrar():
        from flask import get_flashed_messages
        if request.method == "POST":
            nome = request.form.get("nome")
            email = request.form.get("email")
            senha = request.form.get("senha")

            if len(senha) < 8:
                flash("Senha deve ter pelo menos 8 caracteres.", "error")
                return redirect(url_for("auth.registrar"))

            conn = get_test_db()
            exists = conn.execute("SELECT id FROM usuarios WHERE email = ?", (email,)).fetchone()
            if exists:
                flash("Email já cadastrado.", "error")
                return redirect(url_for("auth.registrar"))

            senha_hash = generate_password_hash(senha)
            conn.execute(
                "INSERT INTO usuarios (nome, email, senha, ativo) VALUES (?, ?, ?, 1)",
                (nome, email, senha_hash)
            )
            conn.commit()
            flash("Usuário criado com sucesso!", "success")
            return redirect(url_for("auth.login"))
        msgs = get_flashed_messages(with_categories=True)
        msg_html = ''.join(f'<p class="{cat}">{m}</p>' for cat, m in msgs)
        return f"<html><body><h1>Registrar</h1>{msg_html}</body></html>"

    @auth_bp.route("/alterar_senha", methods=["POST"])
    def alterar_senha():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        senha_atual = request.form.get("senha_atual")
        senha_nova = request.form.get("senha_nova")

        conn = get_test_db()
        row = conn.execute("SELECT senha FROM usuarios WHERE id = ?", (current_user.id,)).fetchone()
        from werkzeug.security import check_password_hash
        if row and check_password_hash(row[0], senha_atual):
            senha_hash = generate_password_hash(senha_nova)
            conn.execute("UPDATE usuarios SET senha = ? WHERE id = ?", (senha_hash, current_user.id))
            conn.commit()
            flash("Senha alterada com sucesso!", "success")
        return redirect(url_for("dashboard.dashboard"))

    dashboard_bp = Blueprint("dashboard", __name__)
    @dashboard_bp.route("/dashboard")
    def dashboard():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        return "<html><body><h1>Dashboard</h1></body></html>"

    lancamentos_bp = Blueprint("lancamentos", __name__)
    @lancamentos_bp.route("/lancamentos")
    def lancamentos():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        return "<html><body><h1>Lançamentos</h1></body></html>"

    @lancamentos_bp.route("/lancamentos/criar", methods=["POST"])
    def criar():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        descricao = request.form.get("descricao")
        valor = int(float(request.form.get("valor", 0)) * 100)  # Convert to cents
        data_competencia = request.form.get("data_competencia", str(date.today()))
        meio_pagamento = request.form.get("meio_pagamento", "Dinheiro")
        id_categoria = request.form.get("id_categoria")
        id_categoria = int(id_categoria) if id_categoria else None

        conn = get_test_db()
        conn.execute(
            """INSERT INTO lancamentos 
            (descricao, valor, data_competencia, meio_pagamento, usuario_id, parcelas, id_categoria)
            VALUES (?, ?, ?, ?, ?, 1, ?)""",
            (descricao, valor, data_competencia, meio_pagamento, current_user.id, id_categoria)
        )
        conn.commit()
        flash("Lançamento criado!", "success")
        return redirect(url_for("lancamentos.lancamentos"))

    @lancamentos_bp.route("/lancamentos/<int:id>/editar", methods=["POST"])
    def editar(id):
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        descricao = request.form.get("descricao")
        valor = int(float(request.form.get("valor", 0)) * 100)

        conn = get_test_db()
        conn.execute(
            "UPDATE lancamentos SET descricao = ?, valor = ? WHERE id = ? AND usuario_id = ?",
            (descricao, valor, id, current_user.id)
        )
        conn.commit()
        return redirect(url_for("lancamentos.lancamentos"))

    @lancamentos_bp.route("/lancamentos/<int:id>/deletar", methods=["POST"])
    def deletar(id):
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        conn = get_test_db()
        conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, current_user.id))
        conn.commit()
        return redirect(url_for("lancamentos.lancamentos"))

    contas_bp = Blueprint("contas", __name__)
    @contas_bp.route("/conta-cartao")
    def conta_cartao():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        return "<html><body><h1>Contas</h1></body></html>"

    @contas_bp.route("/contas/criar", methods=["POST"])
    def criar_conta():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        nome = request.form.get("nome")
        saldo_inicial = int(float(request.form.get("saldo_inicial", 0)) * 100)

        conn = get_test_db()
        conn.execute(
            "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)",
            (nome, saldo_inicial, saldo_inicial, current_user.id)
        )
        conn.commit()
        return redirect(url_for("contas.conta_cartao"))

    @contas_bp.route("/cartoes/criar", methods=["POST"])
    def criar_cartao():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        nome = request.form.get("nome")
        limite = int(float(request.form.get("limite", 0)) * 100)
        dia_fechamento = int(request.form.get("dia_fechamento", 1))
        dia_vencimento = int(request.form.get("dia_vencimento", 10))
        id_conta = int(request.form.get("id_conta", 1))

        conn = get_test_db()
        conn.execute(
            """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (nome, limite, dia_fechamento, dia_vencimento, id_conta, current_user.id)
        )
        conn.commit()
        return redirect(url_for("contas.conta_cartao"))

    config_bp = Blueprint("config", __name__)
    @config_bp.route("/config")
    def config():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        return "<html><body><h1>Configurações</h1></body></html>"

    @config_bp.route("/config/atualizar", methods=["POST"])
    def atualizar_config():
        from flask_login import current_user
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))

        tema = request.form.get("tema", "claro")
        moeda = request.form.get("moeda", "BRL")

        conn = get_test_db()
        conn.execute(
            """INSERT OR REPLACE INTO configuracoes (usuario_id, tema_cor, moeda_padrao)
            VALUES (?, ?, ?)""",
            (current_user.id, tema, moeda)
        )
        conn.commit()
        return redirect(url_for("config.config"))

    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(lancamentos_bp)
    app.register_blueprint(contas_bp)
    app.register_blueprint(config_bp)

    return app


_test_db_conn = None

def get_test_db():
    """Get test database connection."""
    global _test_db_conn
    if _test_db_conn is None:
        _test_db_conn = sqlite3.connect(":memory:", check_same_thread=False)
        _test_db_conn.row_factory = sqlite3.Row
        init_test_database(_test_db_conn)
    return _test_db_conn


def init_test_database(conn):
    """Initialize test database with all required tables.

    BUGFIX: Schema atualizado para refletir o banco real (database.py):
    - senha_tokens.expira_em (não 'expiracao')
    - configuracoes com tema_cor, notif_semanal, moeda_padrao, etc.
    - Tabelas pagamentos_fatura, transferencias, implantacao_inicial adicionadas
    - FIX: Adicionadas tabelas recorrentes_execucoes, orcamentos, patrimonio,
      patrimonio_snapshots, envelopes, envelope_alocacoes, notificacoes,
      importacoes, extrato_itens, regras_categorizacao, score_historico,
      push_subscriptions para completude do schema
    """
    # Core tables
    conn.execute("""
        CREATE TABLE IF NOT EXISTS usuarios (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            senha TEXT NOT NULL,
            casa_id TEXT,
            is_admin INTEGER DEFAULT 0,
            ativo INTEGER DEFAULT 1,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS casas (
            id TEXT PRIMARY KEY,
            nome TEXT,
            codigo TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS contas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            saldo_inicial INTEGER NOT NULL DEFAULT 0,
            saldo_atual INTEGER NOT NULL DEFAULT 0,
            usuario_id INTEGER NOT NULL,
            compartilhada INTEGER DEFAULT 0,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS cartoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            limite INTEGER NOT NULL DEFAULT 0,
            dia_fechamento INTEGER NOT NULL,
            dia_vencimento INTEGER NOT NULL,
            id_conta INTEGER NOT NULL,
            usuario_id INTEGER NOT NULL,
            ativo INTEGER DEFAULT 1,
            FOREIGN KEY (id_conta) REFERENCES contas(id) ON DELETE RESTRICT,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS categorias (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            tipo TEXT NOT NULL CHECK(tipo IN ('Receita','Despesa')),
            usuario_id INTEGER,
            ativo INTEGER DEFAULT 1
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS subcategorias (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            id_categoria INTEGER NOT NULL,
            usuario_id INTEGER,
            ativo INTEGER DEFAULT 1,
            FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS lancamentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            valor INTEGER NOT NULL,
            descricao TEXT NOT NULL,
            data_competencia TEXT NOT NULL,
            id_categoria INTEGER,
            id_subcategoria INTEGER,
            meio_pagamento TEXT NOT NULL,
            ano_mes_fatura TEXT,
            ano_mes_ciclo TEXT,
            usuario_id INTEGER NOT NULL,
            casa_id TEXT,
            compartilhada INTEGER DEFAULT 0,
            parcelas INTEGER DEFAULT 1,
            vencimento TEXT,
            data_pagamento TEXT,
            realizado TEXT DEFAULT 'SIM',
            grupo_parcelas TEXT,
            parcela_atual INTEGER,
            parcelas_total INTEGER,
            fingerprint TEXT,
            cliente_fornecedor TEXT,
            notas TEXT,
            tags TEXT,
            recorrente INTEGER DEFAULT 0,
            periodicidade TEXT,
            FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL,
            FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS recorrentes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            descricao TEXT NOT NULL,
            valor INTEGER NOT NULL,
            dia_vencimento INTEGER NOT NULL,
            meio_pagamento TEXT NOT NULL,
            id_categoria INTEGER,
            id_subcategoria INTEGER,
            usuario_id INTEGER NOT NULL,
            ativo INTEGER DEFAULT 1,
            debito_automatico INTEGER DEFAULT 0,
            frequencia TEXT DEFAULT 'mensal',
            mes_vencimento INTEGER,
            dia_semana INTEGER,
            FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL,
            FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    # FIX: Tabela recorrentes_execucoes — usada por common.py e dashboard.py
    conn.execute("""
        CREATE TABLE IF NOT EXISTS recorrentes_execucoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recorrente_id INTEGER NOT NULL,
            ano_mes TEXT NOT NULL,
            lancamento_id INTEGER NOT NULL,
            usuario_id INTEGER NOT NULL,
            UNIQUE(recorrente_id, ano_mes, usuario_id),
            FOREIGN KEY (recorrente_id) REFERENCES recorrentes(id) ON DELETE CASCADE,
            FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE CASCADE,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    # BUGFIX: Configuracoes schema atualizado para refletir o banco real
    conn.execute("""
        CREATE TABLE IF NOT EXISTS configuracoes (
            usuario_id INTEGER PRIMARY KEY,
            reserva_meses INTEGER NOT NULL DEFAULT 6,
            incluir_pendentes_orcamento INTEGER NOT NULL DEFAULT 1,
            alerta_vencimentos_dias INTEGER NOT NULL DEFAULT 7,
            alerta_orcamento_pct INTEGER NOT NULL DEFAULT 90,
            alerta_limite_cartao_pct INTEGER NOT NULL DEFAULT 85,
            importar_auto_criar INTEGER NOT NULL DEFAULT 1,
            importar_inverter_sinal INTEGER NOT NULL DEFAULT 0,
            importar_cartao_pendente INTEGER NOT NULL DEFAULT 1,
            ai_habilitada INTEGER NOT NULL DEFAULT 0,
            ai_provider TEXT NOT NULL DEFAULT 'off',
            ai_model TEXT NOT NULL DEFAULT '',
            ai_scope TEXT NOT NULL DEFAULT 'aggregates',
            tema_cor TEXT DEFAULT 'coral',
            notif_semanal INTEGER NOT NULL DEFAULT 0,
            moeda_padrao TEXT DEFAULT 'BRL',
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS metas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            descricao TEXT NOT NULL,
            valor_alvo INTEGER NOT NULL,
            valor_atual INTEGER DEFAULT 0,
            data_alvo TEXT,
            usuario_id INTEGER NOT NULL,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER,
            acao TEXT NOT NULL,
            detalhes TEXT,
            timestamp TEXT DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE SET NULL
        )
    """)

    # BUGFIX: Coluna 'expira_em' (consistente com auth.py), não 'expiracao'
    conn.execute("""
        CREATE TABLE IF NOT EXISTS senha_tokens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            token TEXT NOT NULL UNIQUE,
            expira_em TEXT NOT NULL,
            usado INTEGER DEFAULT 0,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS usuario_2fa (
            usuario_id INTEGER PRIMARY KEY,
            secret TEXT NOT NULL,
            ativo INTEGER DEFAULT 0,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    # Tabelas adicionais para testes de integração (pagamento de fatura e implantação)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pagamentos_fatura (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cartao_id INTEGER NOT NULL,
            ano_mes TEXT NOT NULL,
            conta_id INTEGER NOT NULL,
            valor INTEGER NOT NULL,
            data_pagamento TEXT NOT NULL,
            tag TEXT UNIQUE,
            usuario_id INTEGER NOT NULL,
            UNIQUE(cartao_id, ano_mes, usuario_id),
            FOREIGN KEY (cartao_id) REFERENCES cartoes(id) ON DELETE RESTRICT,
            FOREIGN KEY (conta_id) REFERENCES contas(id) ON DELETE RESTRICT,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS transferencias (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            data_competencia TEXT NOT NULL,
            valor INTEGER NOT NULL,
            descricao TEXT NOT NULL,
            conta_origem INTEGER NOT NULL,
            conta_destino INTEGER NOT NULL,
            tag TEXT UNIQUE,
            usuario_id INTEGER NOT NULL,
            FOREIGN KEY (conta_origem) REFERENCES contas(id) ON DELETE RESTRICT,
            FOREIGN KEY (conta_destino) REFERENCES contas(id) ON DELETE RESTRICT,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_inicial (
            usuario_id INTEGER PRIMARY KEY,
            data_base TEXT,
            conta_principal_id INTEGER,
            etapa_contas_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_cartoes_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_recorrencias_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_contratos_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_patrimonio_concluida INTEGER NOT NULL DEFAULT 0,
            revisao_concluida INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_contas_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            conta_id INTEGER NOT NULL,
            conta_nome TEXT NOT NULL,
            data_base TEXT NOT NULL,
            saldo_inicial INTEGER NOT NULL DEFAULT 0,
            saldo_disponivel INTEGER NOT NULL DEFAULT 0,
            is_principal INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, conta_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_cartoes_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            cartao_id INTEGER NOT NULL,
            cartao_nome TEXT NOT NULL,
            conta_id INTEGER,
            conta_nome TEXT,
            data_base TEXT NOT NULL,
            mes_fatura_aberta TEXT,
            limite_total INTEGER NOT NULL DEFAULT 0,
            limite_utilizado INTEGER NOT NULL DEFAULT 0,
            fatura_aberta INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, cartao_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    # FIX: Tabelas adicionais que existem no banco real (database.py)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS orcamentos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            ano_mes TEXT NOT NULL,
            id_categoria INTEGER NOT NULL,
            id_subcategoria INTEGER,
            valor INTEGER NOT NULL DEFAULT 0,
            UNIQUE(usuario_id, ano_mes, id_categoria, id_subcategoria),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
            FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE CASCADE,
            FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS patrimonio (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            tipo TEXT NOT NULL,
            descricao TEXT NOT NULL,
            instituicao TEXT,
            valor INTEGER NOT NULL,
            acumulado INTEGER DEFAULT 0,
            classe_investimento TEXT,
            saldo_devedor INTEGER DEFAULT 0,
            ativo INTEGER NOT NULL DEFAULT 1,
            data_atualizacao TEXT,
            prazo_projeto TEXT,
            ano_alvo INTEGER,
            usuario_id INTEGER NOT NULL,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS patrimonio_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            ano_mes TEXT NOT NULL,
            total_ativos INTEGER NOT NULL,
            total_passivos INTEGER NOT NULL,
            patrimonio_liquido INTEGER NOT NULL,
            total_fixa INTEGER NOT NULL,
            total_variavel INTEGER NOT NULL,
            pct_variavel REAL NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, ano_mes),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS envelopes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            nome TEXT NOT NULL,
            meta INTEGER NOT NULL DEFAULT 0,
            saldo INTEGER NOT NULL DEFAULT 0,
            cor TEXT DEFAULT '#FF385C',
            ativo INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS envelope_alocacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            envelope_id INTEGER NOT NULL,
            usuario_id INTEGER NOT NULL,
            valor INTEGER NOT NULL,
            descricao TEXT,
            data TEXT NOT NULL DEFAULT (date('now')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (envelope_id) REFERENCES envelopes(id) ON DELETE CASCADE,
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS notificacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            tipo TEXT NOT NULL DEFAULT 'info',
            titulo TEXT NOT NULL,
            mensagem TEXT NOT NULL,
            lida INTEGER NOT NULL DEFAULT 0,
            url TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS importacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            nome_arquivo TEXT NOT NULL,
            tipo TEXT,
            linhas_total INTEGER DEFAULT 0,
            linhas_importadas INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS extrato_itens (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            importacao_id INTEGER NOT NULL,
            data TEXT NOT NULL,
            descricao TEXT NOT NULL,
            cliente_fornecedor TEXT,
            valor INTEGER NOT NULL,
            fingerprint TEXT NOT NULL,
            duplicado INTEGER NOT NULL DEFAULT 0,
            aplicado INTEGER NOT NULL DEFAULT 0,
            ignorado INTEGER NOT NULL DEFAULT 0,
            lancamento_id INTEGER,
            id_categoria INTEGER,
            id_subcategoria INTEGER,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, fingerprint),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
            FOREIGN KEY (importacao_id) REFERENCES importacoes(id) ON DELETE CASCADE,
            FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE SET NULL,
            FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL,
            FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS regras_categorizacao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            padrao TEXT NOT NULL,
            id_categoria INTEGER,
            id_subcategoria INTEGER,
            prioridade INTEGER DEFAULT 0,
            ativo INTEGER DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
            FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL,
            FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS score_historico (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            ano_mes TEXT NOT NULL,
            score INTEGER NOT NULL DEFAULT 0,
            nivel TEXT,
            receitas_cent INTEGER DEFAULT 0,
            despesas_cent INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, ano_mes),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            subscription_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)

    conn.commit()


@pytest.fixture
def client(app):
    """Create Flask test client."""
    return app.test_client()


@pytest.fixture
def db():
    """Get database connection for tests."""
    conn = get_test_db()
    # Limpa dados entre testes para evitar UNIQUE constraint errors
    # FIX: Incluindo TODAS as tabelas para limpeza completa
    for table in [
        'envelope_alocacoes', 'envelopes',
        'recorrentes_execucoes',
        'pagamentos_fatura', 'transferencias', 'lancamentos',
        'extrato_itens', 'importacoes',
        'implantacao_cartoes_snapshot', 'implantacao_contas_snapshot', 'implantacao_inicial',
        'configuracoes', 'metas', 'audit_log', 'senha_tokens',
        'usuario_2fa', 'orcamentos',
        'regras_categorizacao', 'score_historico', 'push_subscriptions',
        'notificacoes',
        'subcategorias', 'categorias', 'cartoes', 'contas',
        'patrimonio_snapshots', 'patrimonio',
        'usuarios',
    ]:
        try:
            conn.execute(f"DELETE FROM {table}")
        except Exception:
            pass
    conn.commit()
    return conn


@pytest.fixture
def sample_user(db):
    """Create a sample user in the database."""
    user_data = {
        "nome": "Test User",
        "email": "test@example.com",
        "senha": "TestPassword123!",
        "is_admin": 0,
        "ativo": 1
    }

    senha_hash = generate_password_hash(user_data["senha"])
    cursor = db.execute(
        "INSERT INTO usuarios (nome, email, senha, is_admin, ativo) VALUES (?, ?, ?, ?, ?)",
        (user_data["nome"], user_data["email"], senha_hash, user_data["is_admin"], user_data["ativo"])
    )
    db.commit()

    user_data["id"] = cursor.lastrowid
    user_data["senha_hash"] = senha_hash

    return user_data


@pytest.fixture
def auth_client(client, sample_user):
    """Create authenticated test client."""
    client.post("/login", data={
        "email": sample_user["email"],
        "senha": sample_user["senha"]
    }, follow_redirects=True)
    return client


@pytest.fixture
def sample_categorias(db, sample_user):
    """Create sample categories."""
    categorias = [
        {"nome": "Salário", "tipo": "Receita", "usuario_id": sample_user["id"]},
        {"nome": "Alimentação", "tipo": "Despesa", "usuario_id": sample_user["id"]},
        {"nome": "Transporte", "tipo": "Despesa", "usuario_id": sample_user["id"]},
    ]

    ids = []
    for cat in categorias:
        cursor = db.execute(
            "INSERT INTO categorias (nome, tipo, usuario_id, ativo) VALUES (?, ?, ?, 1)",
            (cat["nome"], cat["tipo"], cat["usuario_id"])
        )
        ids.append(cursor.lastrowid)

    db.commit()

    for i, cat in enumerate(categorias):
        cat["id"] = ids[i]

    return categorias


@pytest.fixture
def sample_contas(db, sample_user):
    """Create sample bank accounts."""
    contas = [
        {"nome": "Conta Corrente", "saldo_inicial": 100000, "usuario_id": sample_user["id"]},
        {"nome": "Poupança", "saldo_inicial": 500000, "usuario_id": sample_user["id"]},
    ]

    ids = []
    for conta in contas:
        cursor = db.execute(
            "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)",
            (conta["nome"], conta["saldo_inicial"], conta["saldo_inicial"], conta["usuario_id"])
        )
        ids.append(cursor.lastrowid)

    db.commit()

    for i, conta in enumerate(contas):
        conta["id"] = ids[i]
        conta["saldo_atual"] = conta["saldo_inicial"]

    return contas


@pytest.fixture
def sample_cartoes(db, sample_user, sample_contas):
    """Create sample credit cards."""
    cartoes = [
        {
            "nome": "Visa Gold",
            "limite": 500000,  # R$ 5000 in cents
            "dia_fechamento": 15,
            "dia_vencimento": 25,
            "id_conta": sample_contas[0]["id"],
            "usuario_id": sample_user["id"],
        },
    ]

    ids = []
    for ca in cartoes:
        cursor = db.execute(
            """INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (ca["nome"], ca["limite"], ca["dia_fechamento"], ca["dia_vencimento"], ca["id_conta"], ca["usuario_id"])
        )
        ids.append(cursor.lastrowid)

    db.commit()

    for i, ca in enumerate(cartoes):
        ca["id"] = ids[i]

    return cartoes


@pytest.fixture
def sample_lancamentos(db, sample_user, sample_categorias):
    """Create sample transactions."""
    lancamentos = [
        {
            "descricao": "Compra supermercado",
            "valor": -15000,  # R$ 150,00 in cents
            "data_competencia": "2024-01-15",
            "meio_pagamento": "Débito",
            "usuario_id": sample_user["id"],
            "id_categoria": sample_categorias[1]["id"]
        },
        {
            "descricao": "Salário mensal",
            "valor": 500000,  # R$ 5000,00 in cents
            "data_competencia": "2024-01-05",
            "meio_pagamento": "Transferência",
            "usuario_id": sample_user["id"],
            "id_categoria": sample_categorias[0]["id"]
        },
    ]

    ids = []
    for lanc in lancamentos:
        cursor = db.execute(
            """INSERT INTO lancamentos 
            (descricao, valor, data_competencia, meio_pagamento, usuario_id, id_categoria, parcelas)
            VALUES (?, ?, ?, ?, ?, ?, 1)""",
            (lanc["descricao"], lanc["valor"], lanc["data_competencia"], 
             lanc["meio_pagamento"], lanc["usuario_id"], lanc.get("id_categoria"))
        )
        ids.append(cursor.lastrowid)

    db.commit()

    for i, lanc in enumerate(lancamentos):
        lanc["id"] = ids[i]

    return lancamentos


# Helper functions
def create_test_user(conn, nome, email, senha, is_admin=0, ativo=1):
    """Create a test user in the database."""
    senha_hash = generate_password_hash(senha)
    cursor = conn.execute(
        "INSERT INTO usuarios (nome, email, senha, is_admin, ativo) VALUES (?, ?, ?, ?, ?)",
        (nome, email, senha_hash, is_admin, ativo)
    )
    conn.commit()
    return cursor.lastrowid


def login(client, email, senha):
    """Login helper function."""
    return client.post("/login", data={"email": email, "senha": senha}, follow_redirects=True)


def create_lancamento(conn, usuario_id, descricao, valor, data, meio_pagamento="Dinheiro", id_categoria=None):
    """Create a transaction in the database."""
    cursor = conn.execute(
        """INSERT INTO lancamentos 
        (descricao, valor, data_competencia, meio_pagamento, usuario_id, id_categoria, parcelas)
        VALUES (?, ?, ?, ?, ?, ?, 1)""",
        (descricao, valor, data, meio_pagamento, usuario_id, id_categoria)
    )
    conn.commit()
    return cursor.lastrowid
