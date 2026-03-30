
import logging
_log = logging.getLogger(__name__)
import os
import re
import sqlite3
import shutil
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime

import tempfile
from pathlib import Path

from taxonomy import (
    canonicalize_category_name,
    canonicalize_subcategory_name,
    category_match_key,
    refine_seed_catalog,
    subcategory_match_key,
)


_logger_db = logging.getLogger(__name__)
_AUTO_SCHEMA_LOGS: set[str] = set()


def registrar_fallback_schema(chave: str, detalhe: str, *, level: str = "warning") -> None:
    chave_norm = str(chave or detalhe or "schema").strip()
    if not chave_norm:
        chave_norm = "schema"
    if chave_norm in _AUTO_SCHEMA_LOGS:
        return
    _AUTO_SCHEMA_LOGS.add(chave_norm)
    log_fn = getattr(_logger_db, level, _logger_db.warning)
    log_fn("[schema-legacy] %s", detalhe)


def registrar_fallback_colunas(contexto: str, tabela: str, colunas: List[str] | Tuple[str, ...] | set[str], *, level: str = "warning") -> None:
    faltantes = [str(c).strip() for c in (colunas or []) if str(c).strip()]
    if not faltantes:
        return
    registrar_fallback_schema(
        f"{contexto}:{tabela}",
        f"Fallback de schema antigo usado em {contexto}: ausentes {tabela}." + ", ".join(faltantes),
        level=level,
    )


def _validar_identificador(nome: str) -> bool:
    """FIX ERRO-001: Valida nomes de tabelas/colunas para prevenir SQL injection em ALTER TABLE."""
    return bool(re.match(r'^[a-zA-Z_][a-zA-Z0-9_]*$', nome))

def _resolve_db_path() -> str:
    """Escolhe um caminho de DB gravável.

    Ordem de preferência:
    1. /data  — volume persistente do Railway (railway.json: mountPath=/data)
    2. /var/data — volume do Render (render.yaml)
    3. <app>/instance — fallback local de desenvolvimento
    4. <app>/ — fallback local (raiz do projeto)
    5. /tmp — último recurso (dados não persistem entre deploys)
    """
    candidates = [
        Path("/var/data"),
        Path("/data"),
        Path(__file__).resolve().parent / "instance",
        Path(__file__).resolve().parent,
    ]

    for directory in candidates:
        try:
            directory.mkdir(parents=True, exist_ok=True)
            test = directory / ".write_test"
            test.write_text("ok", encoding="utf-8")
            try:
                test.unlink()
            except Exception:
                _log.warning('[database] Erro silencioso em: test.unlink()')
                pass
            return str(directory / "controle_financeiro.db")
        except Exception:
            _log.warning('[database] Erro silencioso em: return str(directory / controle_financeiro.db)')
            continue

    return os.path.join(tempfile.gettempdir(), "controle_financeiro.db")


def _auto_db_path() -> str:
    # 1) Variável explícita sempre tem prioridade
    explicit = os.environ.get("DB_PATH", "").strip()
    if explicit:
        return explicit
    # 2) Railway expõe RAILWAY_VOLUME_MOUNT_PATH com o mountPath real do volume
    railway_vol = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if railway_vol:
        return os.path.join(railway_vol, "controle_financeiro.db")
    # 3) Fallback: tenta caminhos graváveis
    return _resolve_db_path()

DB_PATH = _auto_db_path()


# =============================================================================
# MIGRAÇÃO: valores monetários em centavos (INTEGER)
# =============================================================================

def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?",
        (name,),
    ).fetchone()
    return bool(row)

def _ensure_meta(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")

def _get_schema_version(conn: sqlite3.Connection) -> int:
    try:
        _ensure_meta(conn)
        row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if row and row[0] is not None:
            return int(str(row[0]))
    except Exception:
        _log.warning('[database] Erro silencioso em: return int(str(row[0]))')
        pass
    return 0

def _set_schema_version(conn: sqlite3.Connection, v: int) -> None:
    _ensure_meta(conn)
    conn.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version', ?)", (str(int(v)),))


def _ensure_schema_version_table(conn: sqlite3.Connection) -> None:
    """Cria a tabela schema_version se não existir."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at TEXT DEFAULT (datetime('now'))
        )
    """)


def _migration_applied(conn: sqlite3.Connection, version: int) -> bool:
    """Verifica se uma migração já foi aplicada."""
    _ensure_schema_version_table(conn)
    row = conn.execute("SELECT 1 FROM schema_version WHERE version = ?", (version,)).fetchone()
    return row is not None


def _register_migration(conn: sqlite3.Connection, version: int, description: str) -> None:
    """Registra uma migração como aplicada."""
    _ensure_schema_version_table(conn)
    conn.execute(
        "INSERT OR IGNORE INTO schema_version (version, description) VALUES (?, ?)",
        (version, description)
    )


def _needs_centavos_migration(conn: sqlite3.Connection) -> bool:
    if _get_schema_version(conn) >= 2:
        return False
    if not _table_exists(conn, "contas"):
        return False
    try:
        cols = conn.execute("PRAGMA table_info(contas)").fetchall()
        for c in cols:
            if c["name"] == "saldo_inicial":
                t = str(c["type"] or "").upper()
                return ("REAL" in t) or ("NUMERIC" in t) or (t.strip() == "")
    except Exception:
        _log.warning('[database] Erro silencioso em: return (REAL in t) or (NUMERIC in t) or (t.strip()')
        pass
    return False

def _backup_db_file() -> Optional[str]:
    try:
        if not os.path.exists(DB_PATH):
            return None
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = f"{DB_PATH}.bak_{ts}"
        shutil.copy2(DB_PATH, backup)
        return backup
    except Exception:
        _log.warning('[database] Erro silencioso em: return backup')
        return None

def _migrate_money_tables_to_centavos(conn: sqlite3.Connection) -> None:
    # Contas
    if _table_exists(conn, "contas"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS contas__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "nome TEXT NOT NULL, "
            "saldo_inicial INTEGER NOT NULL DEFAULT 0, "
            "saldo_atual INTEGER NOT NULL DEFAULT 0, "
            "usuario_id INTEGER NOT NULL, "
            "compartilhada INTEGER DEFAULT 0, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO contas__new (id, nome, saldo_inicial, saldo_atual, usuario_id, compartilhada) "
            "SELECT id, nome, "
            "CAST(ROUND(COALESCE(saldo_inicial,0)*100,0) AS INTEGER), "
            "CAST(ROUND(COALESCE(saldo_atual,0)*100,0) AS INTEGER), "
            "usuario_id, COALESCE(compartilhada,0) "
            "FROM contas;"
        )
        conn.execute("DROP TABLE contas;")
        conn.execute("ALTER TABLE contas__new RENAME TO contas;")

    # Cartões
    if _table_exists(conn, "cartoes"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cartoes__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "nome TEXT NOT NULL, "
            "limite INTEGER NOT NULL DEFAULT 0, "
            "dia_fechamento INTEGER NOT NULL, "
            "dia_vencimento INTEGER NOT NULL, "
            "id_conta INTEGER NOT NULL, "
            "usuario_id INTEGER NOT NULL, "
            "FOREIGN KEY (id_conta) REFERENCES contas(id) ON DELETE RESTRICT, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO cartoes__new (id, nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) "
            "SELECT id, nome, CAST(ROUND(COALESCE(limite,0)*100,0) AS INTEGER), dia_fechamento, dia_vencimento, id_conta, usuario_id FROM cartoes;"
        )
        conn.execute("DROP TABLE cartoes;")
        conn.execute("ALTER TABLE cartoes__new RENAME TO cartoes;")

    # Lançamentos
    if _table_exists(conn, "lancamentos"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS lancamentos__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "valor INTEGER NOT NULL, "
            "descricao TEXT NOT NULL, "
            "data_competencia TEXT NOT NULL, "
            "id_categoria INTEGER, "
            "id_subcategoria INTEGER, "
            "meio_pagamento TEXT NOT NULL, "
            "ano_mes_fatura TEXT, "
            "usuario_id INTEGER NOT NULL, "
            "casa_id TEXT, "
            "compartilhada INTEGER DEFAULT 0, "
            "parcelas INTEGER DEFAULT 1, "
            "vencimento TEXT, "
            "data_pagamento TEXT, "
            "realizado TEXT DEFAULT 'SIM', "
            "grupo_parcelas TEXT, "
            "parcela_atual INTEGER, "
            "parcelas_total INTEGER, "
            "fingerprint TEXT, "
            "cliente_fornecedor TEXT, "
            "FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, "
            "FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO lancamentos__new (id, valor, descricao, data_competencia, id_categoria, id_subcategoria, meio_pagamento, ano_mes_fatura, usuario_id, casa_id, compartilhada, parcelas, vencimento, data_pagamento, realizado, grupo_parcelas, parcela_atual, parcelas_total, fingerprint, cliente_fornecedor) "
            "SELECT id, CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER), descricao, data_competencia, id_categoria, id_subcategoria, meio_pagamento, ano_mes_fatura, usuario_id, casa_id, COALESCE(compartilhada,0), COALESCE(parcelas,1), vencimento, data_pagamento, COALESCE(realizado,'SIM'), grupo_parcelas, parcela_atual, parcelas_total, fingerprint, cliente_fornecedor "
            "FROM lancamentos;"
        )
        conn.execute("DROP TABLE lancamentos;")
        conn.execute("ALTER TABLE lancamentos__new RENAME TO lancamentos;")

    # Recorrentes
    if _table_exists(conn, "recorrentes"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS recorrentes__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "descricao TEXT NOT NULL, "
            "valor INTEGER NOT NULL, "
            "dia_vencimento INTEGER NOT NULL, "
            "meio_pagamento TEXT NOT NULL, "
            "id_categoria INTEGER, "
            "id_subcategoria INTEGER, "
            "usuario_id INTEGER NOT NULL, "
            "ativo INTEGER DEFAULT 1, "
            "FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, "
            "FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO recorrentes__new (id, descricao, valor, dia_vencimento, meio_pagamento, id_categoria, id_subcategoria, usuario_id, ativo) "
            "SELECT id, descricao, CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER), dia_vencimento, meio_pagamento, id_categoria, id_subcategoria, usuario_id, COALESCE(ativo,1) FROM recorrentes;"
        )
        conn.execute("DROP TABLE recorrentes;")
        conn.execute("ALTER TABLE recorrentes__new RENAME TO recorrentes;")

    # Transferências
    if _table_exists(conn, "transferencias"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS transferencias__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "data_competencia TEXT NOT NULL, "
            "valor INTEGER NOT NULL, "
            "descricao TEXT NOT NULL, "
            "conta_origem INTEGER NOT NULL, "
            "conta_destino INTEGER NOT NULL, "
            "tag TEXT UNIQUE, "
            "usuario_id INTEGER NOT NULL, "
            "FOREIGN KEY (conta_origem) REFERENCES contas(id) ON DELETE RESTRICT, "
            "FOREIGN KEY (conta_destino) REFERENCES contas(id) ON DELETE RESTRICT, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO transferencias__new (id, data_competencia, valor, descricao, conta_origem, conta_destino, tag, usuario_id) "
            "SELECT id, data_competencia, CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER), descricao, conta_origem, conta_destino, tag, usuario_id FROM transferencias;"
        )
        conn.execute("DROP TABLE transferencias;")
        conn.execute("ALTER TABLE transferencias__new RENAME TO transferencias;")

    # Pagamentos de fatura
    if _table_exists(conn, "pagamentos_fatura"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS pagamentos_fatura__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "cartao_id INTEGER NOT NULL, "
            "ano_mes TEXT NOT NULL, "
            "conta_id INTEGER NOT NULL, "
            "valor INTEGER NOT NULL, "
            "data_pagamento TEXT NOT NULL, "
            "tag TEXT UNIQUE, "
            "usuario_id INTEGER NOT NULL, "
            "UNIQUE(cartao_id, ano_mes, usuario_id), "
            "FOREIGN KEY (cartao_id) REFERENCES cartoes(id) ON DELETE RESTRICT, "
            "FOREIGN KEY (conta_id) REFERENCES contas(id) ON DELETE RESTRICT, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO pagamentos_fatura__new (id, cartao_id, ano_mes, conta_id, valor, data_pagamento, tag, usuario_id) "
            "SELECT id, cartao_id, ano_mes, conta_id, CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER), data_pagamento, tag, usuario_id FROM pagamentos_fatura;"
        )
        conn.execute("DROP TABLE pagamentos_fatura;")
        conn.execute("ALTER TABLE pagamentos_fatura__new RENAME TO pagamentos_fatura;")

    # Orçamentos
    if _table_exists(conn, "orcamentos"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS orcamentos__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "usuario_id INTEGER NOT NULL, "
            "ano_mes TEXT NOT NULL, "
            "id_categoria INTEGER NOT NULL, "
            "id_subcategoria INTEGER, "
            "valor INTEGER NOT NULL DEFAULT 0, "
            "UNIQUE(usuario_id, ano_mes, id_categoria, id_subcategoria), "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE, "
            "FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE CASCADE, "
            "FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO orcamentos__new (id, usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
            "SELECT id, usuario_id, ano_mes, id_categoria, id_subcategoria, CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER) FROM orcamentos;"
        )
        conn.execute("DROP TABLE orcamentos;")
        conn.execute("ALTER TABLE orcamentos__new RENAME TO orcamentos;")

    # Extrato itens
    if _table_exists(conn, "extrato_itens"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS extrato_itens__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "usuario_id INTEGER NOT NULL, "
            "importacao_id INTEGER NOT NULL, "
            "data TEXT NOT NULL, "
            "descricao TEXT NOT NULL, "
            "cliente_fornecedor TEXT, "
            "valor INTEGER NOT NULL, "
            "fingerprint TEXT NOT NULL, "
            "duplicado INTEGER NOT NULL DEFAULT 0, "
            "aplicado INTEGER NOT NULL DEFAULT 0, "
            "ignorado INTEGER NOT NULL DEFAULT 0, "
            "lancamento_id INTEGER, "
            "id_categoria INTEGER, "
            "id_subcategoria INTEGER, "
            "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
            "UNIQUE(usuario_id, fingerprint), "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE, "
            "FOREIGN KEY (importacao_id) REFERENCES importacoes(id) ON DELETE CASCADE, "
            "FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE SET NULL, "
            "FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, "
            "FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL"
            ");"
        )
        conn.execute(
            "INSERT INTO extrato_itens__new (id, usuario_id, importacao_id, data, descricao, cliente_fornecedor, valor, fingerprint, duplicado, aplicado, ignorado, lancamento_id, id_categoria, id_subcategoria, created_at) "
            "SELECT id, usuario_id, importacao_id, data, descricao, cliente_fornecedor, CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER), fingerprint, duplicado, aplicado, ignorado, lancamento_id, id_categoria, id_subcategoria, created_at "
            "FROM extrato_itens;"
        )
        conn.execute("DROP TABLE extrato_itens;")
        conn.execute("ALTER TABLE extrato_itens__new RENAME TO extrato_itens;")

    # Patrimônio snapshots
    if _table_exists(conn, "patrimonio_snapshots"):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS patrimonio_snapshots__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "usuario_id INTEGER NOT NULL, "
            "ano_mes TEXT NOT NULL, "
            "total_ativos INTEGER NOT NULL, "
            "total_passivos INTEGER NOT NULL, "
            "patrimonio_liquido INTEGER NOT NULL, "
            "total_fixa INTEGER NOT NULL, "
            "total_variavel INTEGER NOT NULL, "
            "pct_variavel REAL NOT NULL, "
            "created_at TEXT NOT NULL DEFAULT (datetime('now')), "
            "UNIQUE(usuario_id, ano_mes), "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO patrimonio_snapshots__new (id, usuario_id, ano_mes, total_ativos, total_passivos, patrimonio_liquido, total_fixa, total_variavel, pct_variavel, created_at) "
            "SELECT id, usuario_id, ano_mes, "
            "CAST(ROUND(COALESCE(total_ativos,0)*100,0) AS INTEGER), "
            "CAST(ROUND(COALESCE(total_passivos,0)*100,0) AS INTEGER), "
            "CAST(ROUND(COALESCE(patrimonio_liquido,0)*100,0) AS INTEGER), "
            "CAST(ROUND(COALESCE(total_fixa,0)*100,0) AS INTEGER), "
            "CAST(ROUND(COALESCE(total_variavel,0)*100,0) AS INTEGER), "
            "COALESCE(pct_variavel,0), created_at "
            "FROM patrimonio_snapshots;"
        )
        conn.execute("DROP TABLE patrimonio_snapshots;")
        conn.execute("ALTER TABLE patrimonio_snapshots__new RENAME TO patrimonio_snapshots;")

    # Patrimônio
    if _table_exists(conn, "patrimonio"):
        patrimonio_cols = conn.execute("PRAGMA table_info(patrimonio)").fetchall()
        patrimonio_has_ativo = any(((c["name"] if isinstance(c, sqlite3.Row) else c[1]) == 'ativo') for c in patrimonio_cols)
        ativo_select = "COALESCE(ativo, 1)" if patrimonio_has_ativo else "1"
        conn.execute(
            "CREATE TABLE IF NOT EXISTS patrimonio__new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "tipo TEXT NOT NULL, "
            "descricao TEXT NOT NULL, "
            "instituicao TEXT, "
            "valor INTEGER NOT NULL, "
            "acumulado INTEGER DEFAULT 0, "
            "classe_investimento TEXT, "
            "saldo_devedor INTEGER DEFAULT 0, "
            "ativo INTEGER NOT NULL DEFAULT 1, "
            "data_atualizacao TEXT, "
            "prazo_projeto TEXT, "
            "ano_alvo INTEGER, "
            "usuario_id INTEGER NOT NULL, "
            "FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE"
            ");"
        )
        conn.execute(
            "INSERT INTO patrimonio__new (id, tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, ativo, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) "
            "SELECT id, tipo, descricao, instituicao, "
            "CAST(ROUND(COALESCE(valor,0)*100,0) AS INTEGER), "
            "CAST(ROUND(COALESCE(acumulado,0)*100,0) AS INTEGER), "
            "classe_investimento, "
            "CAST(ROUND(COALESCE(saldo_devedor,0)*100,0) AS INTEGER), "
            f"{ativo_select}, "
            "data_atualizacao, prazo_projeto, ano_alvo, usuario_id "
            "FROM patrimonio;"
        )
        conn.execute("DROP TABLE patrimonio;")
        conn.execute("ALTER TABLE patrimonio__new RENAME TO patrimonio;")


def maybe_migrar_para_centavos() -> None:
    if not os.path.exists(DB_PATH):
        return
    with get_db_connection() as conn:
        _ensure_meta(conn)
        conn.commit()  # garante que a tabela meta é persistida antes de qualquer leitura
        if not _needs_centavos_migration(conn):
            try:
                cols = conn.execute("PRAGMA table_info(contas)").fetchall() if _table_exists(conn, "contas") else []
                for c in cols:
                    if c["name"] == "saldo_inicial":
                        t = str(c["type"] or "").upper()
                        if "INT" in t:
                            _set_schema_version(conn, 2)
                            conn.commit()
                        break
            except Exception:
                _log.warning('[database] Erro silencioso em: break')
                pass
            return

    _backup_db_file()
    with get_db_connection() as conn:
        conn.execute("PRAGMA foreign_keys = OFF;")
        _migrate_money_tables_to_centavos(conn)
        _set_schema_version(conn, 2)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON;")

@contextmanager
def get_db_connection():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
    except Exception:
        _log.warning('[database] Erro silencioso em: conn.execute(PRAGMA busy_timeout = 5000;)')
        pass
    try:
        yield conn
    except sqlite3.DatabaseError as e:
        _log.exception('[database] Falha de banco durante uso da conexão: %s', e)
        try:
            conn.rollback()
        except Exception:
            _log.warning('[database] Erro silencioso em: conn.rollback()')
            pass
        raise
    except Exception:
        # Não rotular erro de template/rota como erro de banco. Ainda assim, faz rollback defensivo.
        try:
            conn.rollback()
        except Exception:
            _log.warning('[database] Erro silencioso em: conn.rollback()')
            pass
        raise
    finally:
        conn.close()

def _load_seed_catalog() -> Dict[str, Dict[str, List[str]]]:
    try:
        base_dir = os.path.dirname(__file__)
        path = os.path.join(base_dir, "seed_catalog.json")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                data = f.read()
            import json as _json
            return refine_seed_catalog(_json.loads(data))
    except Exception:
        _log.warning('[database] Erro silencioso em: return _json.loads(data)')
        pass
    return {"Receita": {}, "Despesa": {}}

def _seed_catalog_if_needed(conn: sqlite3.Connection) -> None:
    catalog = _load_seed_catalog()
    if not catalog:
        return

    existing_rows = conn.execute("SELECT id, nome, tipo, usuario_id FROM categorias").fetchall()
    cat_map: Dict[Tuple[str, str], Tuple[int, Optional[int]]] = {}
    for r in existing_rows:
        key = (str(r["tipo"]), str(r["nome"]).strip())
        if key in cat_map:
            prev_uid = cat_map[key][1]
            if prev_uid is None and r["usuario_id"] is not None:
                cat_map[key] = (int(r["id"]), int(r["usuario_id"]))
        else:
            cat_map[key] = (int(r["id"]), int(r["usuario_id"]) if r["usuario_id"] is not None else None)

    for tipo, cats in catalog.items():
        for cat_nome_raw in (cats or {}).keys():
            cat_nome = (cat_nome_raw or "").strip()
            if not cat_nome:
                continue
            key = (tipo, cat_nome)
            if key not in cat_map:
                cur = conn.execute(
                    "INSERT INTO categorias (nome, tipo, usuario_id, ativo) VALUES (?, ?, NULL, 1)",
                    (cat_nome, tipo),
                )
                cat_map[key] = (int(cur.lastrowid), None)

    for tipo, cats in catalog.items():
        for cat_nome_raw, subs in (cats or {}).items():
            cat_nome = (cat_nome_raw or "").strip()
            if not cat_nome:
                continue
            key = (tipo, cat_nome)
            if key not in cat_map:
                continue
            cat_id, cat_uid = cat_map[key]
            for sub_nome in subs or []:
                sub_nome = (sub_nome or "").strip()
                if not sub_nome:
                    continue
                row = conn.execute(
                    "SELECT 1 FROM subcategorias WHERE id_categoria = ? AND nome = ? AND (usuario_id = ? OR (usuario_id IS NULL AND ? IS NULL))",
                    (cat_id, sub_nome, cat_uid, cat_uid),
                ).fetchone()
                if not row:
                    conn.execute(
                        "INSERT INTO subcategorias (nome, id_categoria, usuario_id, ativo) VALUES (?, ?, ?, 1)",
                        (sub_nome, cat_id, cat_uid),
                    )


def _merge_orcamentos_categoria(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    if old_id == new_id or not _table_exists(conn, 'orcamentos') or not _col_exists(conn, 'orcamentos', 'id_categoria'):
        return
    rows = conn.execute(
        "SELECT id, usuario_id, ano_mes, id_subcategoria, valor FROM orcamentos WHERE id_categoria = ?",
        (old_id,),
    ).fetchall()
    for row in rows:
        row_id = int(row['id'])
        uid = int(row['usuario_id'])
        ano_mes = str(row['ano_mes'])
        sub_id = row['id_subcategoria']
        valor = int(row['valor'] or 0)
        if sub_id is None:
            existing = conn.execute(
                "SELECT id, valor FROM orcamentos WHERE usuario_id = ? AND ano_mes = ? AND id_categoria = ? AND id_subcategoria IS NULL AND id <> ?",
                (uid, ano_mes, new_id, row_id),
            ).fetchone()
        else:
            existing = conn.execute(
                "SELECT id, valor FROM orcamentos WHERE usuario_id = ? AND ano_mes = ? AND id_categoria = ? AND id_subcategoria = ? AND id <> ?",
                (uid, ano_mes, new_id, int(sub_id), row_id),
            ).fetchone()
        if existing:
            conn.execute("UPDATE orcamentos SET valor = ? WHERE id = ?", (int(existing['valor'] or 0) + valor, int(existing['id'])))
            conn.execute("DELETE FROM orcamentos WHERE id = ?", (row_id,))
        else:
            conn.execute("UPDATE orcamentos SET id_categoria = ? WHERE id = ?", (new_id, row_id))


def _merge_orcamentos_subcategoria(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    if old_id == new_id or not _table_exists(conn, 'orcamentos') or not _col_exists(conn, 'orcamentos', 'id_subcategoria'):
        return
    rows = conn.execute(
        "SELECT id, usuario_id, ano_mes, id_categoria, valor FROM orcamentos WHERE id_subcategoria = ?",
        (old_id,),
    ).fetchall()
    for row in rows:
        row_id = int(row['id'])
        uid = int(row['usuario_id'])
        ano_mes = str(row['ano_mes'])
        cat_id = int(row['id_categoria'])
        valor = int(row['valor'] or 0)
        existing = conn.execute(
            "SELECT id, valor FROM orcamentos WHERE usuario_id = ? AND ano_mes = ? AND id_categoria = ? AND id_subcategoria = ? AND id <> ?",
            (uid, ano_mes, cat_id, new_id, row_id),
        ).fetchone()
        if existing:
            conn.execute("UPDATE orcamentos SET valor = ? WHERE id = ?", (int(existing['valor'] or 0) + valor, int(existing['id'])))
            conn.execute("DELETE FROM orcamentos WHERE id = ?", (row_id,))
        else:
            conn.execute("UPDATE orcamentos SET id_subcategoria = ? WHERE id = ?", (new_id, row_id))


def _remap_categoria_refs(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    if old_id == new_id:
        return
    for table in ['lancamentos', 'recorrentes', 'regras_categorizacao', 'extrato_itens', 'financiamentos', 'consorcios']:
        if _table_exists(conn, table) and _col_exists(conn, table, 'id_categoria'):
            conn.execute(f"UPDATE {table} SET id_categoria = ? WHERE id_categoria = ?", (new_id, old_id))
    if _table_exists(conn, 'subcategorias') and _col_exists(conn, 'subcategorias', 'id_categoria'):
        conn.execute("UPDATE subcategorias SET id_categoria = ? WHERE id_categoria = ?", (new_id, old_id))
    _merge_orcamentos_categoria(conn, old_id, new_id)


def _remap_subcategoria_refs(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    if old_id == new_id:
        return
    for table in ['lancamentos', 'recorrentes', 'regras_categorizacao', 'extrato_itens']:
        if _table_exists(conn, table) and _col_exists(conn, table, 'id_subcategoria'):
            conn.execute(f"UPDATE {table} SET id_subcategoria = ? WHERE id_subcategoria = ?", (new_id, old_id))
    _merge_orcamentos_subcategoria(conn, old_id, new_id)


def _normalizar_taxonomia_cadastrada(conn: sqlite3.Connection) -> None:
    if _table_exists(conn, 'categorias'):
        rows = conn.execute("SELECT id, nome, tipo FROM categorias WHERE COALESCE(ativo,1)=1").fetchall()
        for row in rows:
            nome_atual = str(row['nome'] or '').strip()
            nome_canon = canonicalize_category_name(row['tipo'], nome_atual)
            if nome_canon and nome_canon != nome_atual:
                conn.execute("UPDATE categorias SET nome = ? WHERE id = ?", (nome_canon, int(row['id'])))

    if _table_exists(conn, 'subcategorias') and _table_exists(conn, 'categorias'):
        rows = conn.execute(
            """
            SELECT s.id, s.nome, s.id_categoria, c.nome AS categoria_nome, c.tipo AS categoria_tipo
              FROM subcategorias s
              JOIN categorias c ON c.id = s.id_categoria
             WHERE COALESCE(s.ativo,1)=1 AND COALESCE(c.ativo,1)=1
            """
        ).fetchall()
        for row in rows:
            nome_atual = str(row['nome'] or '').strip()
            nome_canon = canonicalize_subcategory_name(row['categoria_tipo'], row['categoria_nome'], nome_atual)
            if nome_canon and nome_canon != nome_atual:
                conn.execute("UPDATE subcategorias SET nome = ? WHERE id = ?", (nome_canon, int(row['id'])))


def _dedupe_categorias_subcategorias(conn: sqlite3.Connection) -> None:
    if not _table_exists(conn, 'categorias') or not _table_exists(conn, 'subcategorias'):
        return

    _normalizar_taxonomia_cadastrada(conn)

    cat_rows = conn.execute(
        "SELECT id, nome, tipo, usuario_id FROM categorias WHERE COALESCE(ativo,1)=1 ORDER BY COALESCE(usuario_id,-1), tipo, nome, id"
    ).fetchall()
    seen_cat: Dict[Tuple[int, str, str], int] = {}
    for row in cat_rows:
        owner_key = int(row['usuario_id']) if row['usuario_id'] is not None else -1
        tipo_key, nome_key = category_match_key(row['tipo'], row['nome'])
        key = (owner_key, tipo_key, nome_key)
        cat_id = int(row['id'])
        canonical = seen_cat.get(key)
        if canonical is None:
            seen_cat[key] = cat_id
            continue
        _remap_categoria_refs(conn, cat_id, canonical)
        if _col_exists(conn, 'categorias', 'ativo'):
            conn.execute("UPDATE categorias SET ativo = 0 WHERE id = ?", (cat_id,))
        registrar_fallback_schema(
            f"dedupe-categoria:{owner_key}:{tipo_key}:{nome_key}",
            f"Categoria duplicada consolidada automaticamente: categorias {cat_id} -> {canonical}",
            level='info',
        )

    sub_rows = conn.execute(
        """
        SELECT s.id, s.nome, s.id_categoria, s.usuario_id, c.nome AS categoria_nome, c.tipo AS categoria_tipo
          FROM subcategorias s
          JOIN categorias c ON c.id = s.id_categoria
         WHERE COALESCE(s.ativo,1)=1 AND COALESCE(c.ativo,1)=1
         ORDER BY COALESCE(s.usuario_id,-1), s.id_categoria, s.nome, s.id
        """
    ).fetchall()
    seen_sub: Dict[Tuple[int, int, str], int] = {}
    for row in sub_rows:
        owner_key = int(row['usuario_id']) if row['usuario_id'] is not None else -1
        cat_id = int(row['id_categoria'])
        _, _, nome_key = subcategory_match_key(row['categoria_tipo'], row['categoria_nome'], row['nome'])
        key = (owner_key, cat_id, nome_key)
        sub_id = int(row['id'])
        canonical = seen_sub.get(key)
        if canonical is None:
            seen_sub[key] = sub_id
            continue
        _remap_subcategoria_refs(conn, sub_id, canonical)
        if _col_exists(conn, 'subcategorias', 'ativo'):
            conn.execute("UPDATE subcategorias SET ativo = 0 WHERE id = ?", (sub_id,))
        registrar_fallback_schema(
            f"dedupe-subcategoria:{owner_key}:{cat_id}:{nome_key}",
            f"Subcategoria duplicada consolidada automaticamente: subcategorias {sub_id} -> {canonical}",
            level='info',
        )

def _ensure_user_config(conn: sqlite3.Connection, usuario_id: int) -> Dict[str, Any]:
    conn.execute("INSERT OR IGNORE INTO configuracoes (usuario_id) VALUES (?)", (usuario_id,))
    row = conn.execute(
        """
        SELECT reserva_meses, incluir_pendentes_orcamento, alerta_vencimentos_dias, alerta_orcamento_pct, 
               alerta_limite_cartao_pct, importar_auto_criar, importar_inverter_sinal, importar_cartao_pendente,
               ai_habilitada, ai_provider, ai_model, ai_scope, tema_cor, notif_semanal,
               dashboard_widgets, moeda_padrao
        FROM configuracoes WHERE usuario_id = ?
        """, (usuario_id,),
    ).fetchone()

    def _ival(key: str, default: int) -> int:
        try:
            if row and row[key] is not None:
                return int(row[key])
        except Exception:
            _log.warning('[database] Erro silencioso em: return int(row[key])')
            pass
        return int(default)

    def _sval(key: str, default: str) -> str:
        try:
            if row and row[key] is not None:
                return str(row[key])
        except Exception:
            _log.warning('[database] Erro silencioso em: return str(row[key])')
            pass
        return str(default)

    return {
        "reserva_meses": _ival("reserva_meses", 6),
        "incluir_pendentes_orcamento": _ival("incluir_pendentes_orcamento", 1),
        "alerta_vencimentos_dias": _ival("alerta_vencimentos_dias", 7),
        "alerta_orcamento_pct": _ival("alerta_orcamento_pct", 90),
        "alerta_limite_cartao_pct": _ival("alerta_limite_cartao_pct", 85),
        "importar_auto_criar": _ival("importar_auto_criar", 1),
        "importar_inverter_sinal": _ival("importar_inverter_sinal", 0),
        "importar_cartao_pendente": _ival("importar_cartao_pendente", 1),
        "ai_habilitada": _ival("ai_habilitada", 0),
        "ai_provider": _sval("ai_provider", "off"),
        "ai_model": _sval("ai_model", ""),
        "ai_scope": _sval("ai_scope", "aggregates"),
        "tema_cor": _sval("tema_cor", "coral"),
        "notif_semanal": _ival("notif_semanal", 1),
        "dashboard_widgets": _sval("dashboard_widgets", "saldo,burnrate,orcamento,metas,patrimonio,score,assinaturas"),
        "moeda_padrao": _sval("moeda_padrao", "BRL"),
    }

def _col_exists(conn: sqlite3.Connection, table: str, col: str) -> bool:
    rows = conn.execute(
        "SELECT 1 FROM pragma_table_info(?) WHERE name = ?",
        (table, col),
    ).fetchone()
    return rows is not None


def _normalize_add_column_definition(definition: str, col: str) -> tuple[str, bool]:
    raw = ' '.join(str(definition or '').split())
    if "DEFAULT (datetime('now'))" in raw:
        base_type = raw.split()[0] if raw else 'TEXT'
        return base_type, True
    return str(definition), False


def _backfill_added_column(conn: sqlite3.Connection, table: str, col: str, definition: str) -> None:
    if not (_validar_identificador(table) and _validar_identificador(col)):
        return
    normalized = ' '.join(str(definition or '').split()).lower()
    if "datetime('now')" in normalized and col in {'created_at', 'updated_at'}:
        try:
            conn.execute(f"UPDATE {table} SET {col} = datetime('now') WHERE {col} IS NULL OR CAST({col} AS TEXT) = ''")
        except Exception as e:
            _logger_db.warning('[schema-legacy] Erro ao preencher coluna %s.%s após migração: %s', table, col, e)


def _ensure_column_logged(conn: sqlite3.Connection, table: str, col: str, definition: str) -> None:
    if not _table_exists(conn, table):
        return
    if _col_exists(conn, table, col):
        return
    if not (_validar_identificador(table) and _validar_identificador(col)):
        _logger_db.warning('[schema-legacy] Identificador inválido ignorado em compatibilidade: %s.%s', table, col)
        return
    sql_definition, used_legacy_default = _normalize_add_column_definition(definition, col)
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {sql_definition}")
        _backfill_added_column(conn, table, col, definition)
        registrar_fallback_schema(
            f"auto-column:{table}.{col}",
            f"Coluna criada automaticamente: {table}.{col}",
            level="info",
        )
        if used_legacy_default:
            registrar_fallback_schema(
                f"auto-column-legacy-default:{table}.{col}",
                f"Fallback de schema antigo em {table}.{col}: default dinâmico ajustado para compatibilidade SQLite no ALTER TABLE.",
                level="info",
            )
    except sqlite3.OperationalError as e:
        if "duplicate column name" not in str(e).lower():
            _logger_db.warning('[schema-legacy] Erro ao adicionar coluna %s.%s: %s', table, col, e)


def ensure_defensive_schema_compatibility(conn: sqlite3.Connection) -> None:
    priority_tables_sql = {
        'financiamentos': """
            CREATE TABLE IF NOT EXISTS financiamentos (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id      INTEGER NOT NULL,
                nome            TEXT    NOT NULL,
                pv              INTEGER NOT NULL DEFAULT 0,
                taxa_mes        REAL    NOT NULL DEFAULT 0,
                prazo           INTEGER NOT NULL DEFAULT 12,
                sistema         TEXT    NOT NULL DEFAULT 'PRICE',
                data_inicio     TEXT    NOT NULL,
                id_categoria    INTEGER,
                id_conta        INTEGER,
                parcelas_pagas  INTEGER NOT NULL DEFAULT 0,
                ativo           INTEGER NOT NULL DEFAULT 1,
                created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
            )
        """,
        'consorcios': """
            CREATE TABLE IF NOT EXISTS consorcios (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id        INTEGER NOT NULL,
                nome              TEXT    NOT NULL,
                valor_credito     INTEGER NOT NULL DEFAULT 0,
                parcela_valor     INTEGER NOT NULL DEFAULT 0,
                total_parcelas    INTEGER NOT NULL DEFAULT 1,
                taxa_adm_pct      REAL    NOT NULL DEFAULT 0,
                data_inicio       TEXT    NOT NULL,
                id_categoria      INTEGER,
                id_conta          INTEGER,
                parcela_atual     INTEGER NOT NULL DEFAULT 0,
                contemplado       INTEGER NOT NULL DEFAULT 0,
                data_contemplacao TEXT,
                lance_valor       INTEGER NOT NULL DEFAULT 0,
                id_recorrente     INTEGER,
                ativo             INTEGER NOT NULL DEFAULT 1,
                created_at        TEXT    NOT NULL DEFAULT (datetime('now'))
            )
        """,
        'implantacao_inicial': """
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
        """,
        'implantacao_contas_snapshot': """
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
        """,
        'implantacao_cartoes_snapshot': """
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
        """,
        'implantacao_recorrentes_snapshot': """
            CREATE TABLE IF NOT EXISTS implantacao_recorrentes_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                recorrente_id INTEGER NOT NULL,
                descricao TEXT NOT NULL,
                valor INTEGER NOT NULL DEFAULT 0,
                natureza TEXT,
                frequencia TEXT,
                proxima_execucao TEXT,
                meio_pagamento TEXT,
                meio_label TEXT,
                categoria_nome TEXT,
                subcategoria_nome TEXT,
                status_mes TEXT,
                data_base TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, recorrente_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """,
        'implantacao_financiamentos_snapshot': """
            CREATE TABLE IF NOT EXISTS implantacao_financiamentos_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                financiamento_id INTEGER NOT NULL,
                nome TEXT NOT NULL,
                data_base TEXT NOT NULL,
                parcela_atual INTEGER NOT NULL DEFAULT 0,
                parcelas_total INTEGER NOT NULL DEFAULT 0,
                saldo_devedor_snapshot INTEGER NOT NULL DEFAULT 0,
                status TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, financiamento_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """,
        'implantacao_consorcios_snapshot': """
            CREATE TABLE IF NOT EXISTS implantacao_consorcios_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                consorcio_id INTEGER NOT NULL,
                nome TEXT NOT NULL,
                data_base TEXT NOT NULL,
                parcela_atual INTEGER NOT NULL DEFAULT 0,
                total_parcelas INTEGER NOT NULL DEFAULT 0,
                valor_credito INTEGER NOT NULL DEFAULT 0,
                contemplado INTEGER NOT NULL DEFAULT 0,
                status TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, consorcio_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """,
        'implantacao_dividas_snapshot': """
            CREATE TABLE IF NOT EXISTS implantacao_dividas_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                patrimonio_id INTEGER NOT NULL,
                descricao TEXT NOT NULL,
                instituicao TEXT,
                saldo_devedor INTEGER NOT NULL DEFAULT 0,
                status TEXT,
                data_base TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, patrimonio_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """,
        'ia_operacional_feedback': """
            CREATE TABLE IF NOT EXISTS ia_operacional_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                descricao_norm TEXT NOT NULL,
                descricao_hash TEXT NOT NULL,
                meio_sugerido TEXT NOT NULL DEFAULT '',
                periodicidade_sugerida TEXT NOT NULL DEFAULT '',
                debito_sugerido INTEGER NOT NULL DEFAULT 0,
                transferencia_sugerida INTEGER NOT NULL DEFAULT 0,
                conta_origem_sugerida INTEGER NOT NULL DEFAULT 0,
                conta_destino_sugerida INTEGER NOT NULL DEFAULT 0,
                meio_aplicado TEXT NOT NULL DEFAULT '',
                periodicidade_aplicada TEXT NOT NULL DEFAULT '',
                debito_aplicado INTEGER NOT NULL DEFAULT 0,
                transferencia_aplicada INTEGER NOT NULL DEFAULT 0,
                conta_origem_aplicada INTEGER NOT NULL DEFAULT 0,
                conta_destino_aplicada INTEGER NOT NULL DEFAULT 0,
                fonte_sugestao TEXT NOT NULL DEFAULT '',
                confianca_sugestao REAL,
                aceita INTEGER NOT NULL DEFAULT 0,
                canal TEXT NOT NULL DEFAULT '',
                total_confirmacoes INTEGER NOT NULL DEFAULT 0,
                total_correcoes INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, descricao_hash, meio_aplicado, periodicidade_aplicada, debito_aplicado, transferencia_aplicada, conta_origem_aplicada, conta_destino_aplicada)
            )
        """,
        'ia_categorizacao_feedback': """
            CREATE TABLE IF NOT EXISTS ia_categorizacao_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                descricao_norm TEXT NOT NULL,
                descricao_hash TEXT NOT NULL,
                meio_pagamento TEXT NOT NULL DEFAULT '',
                id_categoria_sugerida INTEGER,
                id_subcategoria_sugerida INTEGER,
                id_categoria_aplicada INTEGER NOT NULL,
                id_subcategoria_aplicada INTEGER,
                fonte_sugestao TEXT NOT NULL DEFAULT '',
                confianca_sugestao REAL,
                aceita INTEGER NOT NULL DEFAULT 0,
                canal TEXT NOT NULL DEFAULT '',
                total_confirmacoes INTEGER NOT NULL DEFAULT 0,
                total_correcoes INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, descricao_hash, meio_pagamento)
            )
        """,
        'implantacao_patrimonio_snapshot': """
            CREATE TABLE IF NOT EXISTS implantacao_patrimonio_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                patrimonio_id INTEGER NOT NULL,
                tipo TEXT NOT NULL,
                descricao TEXT NOT NULL,
                instituicao TEXT,
                valor_referencia INTEGER NOT NULL DEFAULT 0,
                acumulado INTEGER NOT NULL DEFAULT 0,
                classe_investimento TEXT,
                prazo_projeto TEXT,
                ano_alvo INTEGER,
                data_base TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, patrimonio_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """,
    }
    for create_sql in priority_tables_sql.values():
        conn.execute(create_sql)

    compatibility_cols = {
        'usuarios': {
            'casa_id': 'TEXT',
        },
        'lancamentos': {
            'casa_id': 'TEXT',
            'ano_mes_fatura': 'TEXT',
            'ano_mes_ciclo': 'TEXT',
            'compartilhada': 'INTEGER DEFAULT 0',
            'parcelas': 'INTEGER DEFAULT 1',
            'vencimento': 'TEXT',
            'data_pagamento': 'TEXT',
            "realizado": "TEXT DEFAULT 'SIM'",
            'grupo_parcelas': 'TEXT',
            'parcela_atual': 'INTEGER',
            'parcelas_total': 'INTEGER',
            'fingerprint': 'TEXT',
            'cliente_fornecedor': 'TEXT',
            'notas': 'TEXT',
            'tags': 'TEXT',
            'recorrente': 'INTEGER DEFAULT 0',
            'periodicidade': 'TEXT',
        },
        'categorias': {
            'ativo': 'INTEGER DEFAULT 1',
        },
        'subcategorias': {
            'ativo': 'INTEGER DEFAULT 1',
        },
        'cartoes': {
            'ativo': 'INTEGER DEFAULT 1',
        },
        'recorrentes': {
            'ativo': 'INTEGER DEFAULT 1',
            'debito_automatico': 'INTEGER NOT NULL DEFAULT 0',
            'frequencia': "TEXT NOT NULL DEFAULT 'mensal'",
            'mes_vencimento': 'INTEGER DEFAULT NULL',
            'dia_semana': 'INTEGER DEFAULT NULL',
        },
        'financiamentos': {
            'id_conta': 'INTEGER',
            'parcelas_pagas': 'INTEGER NOT NULL DEFAULT 0',
            'valor_total': 'INTEGER NOT NULL DEFAULT 0',
            'valor_entrada': 'INTEGER NOT NULL DEFAULT 0',
            'id_patrimonio_bem': 'INTEGER',
            'id_patrimonio_divida': 'INTEGER',
            'status': "TEXT NOT NULL DEFAULT 'EM_ANDAMENTO'",
            'ativo': 'INTEGER NOT NULL DEFAULT 1',
        },
        'consorcios': {
            'id_conta': 'INTEGER',
            'id_recorrente': 'INTEGER',
            'id_patrimonio_projeto': 'INTEGER',
            'id_patrimonio_bem': 'INTEGER',
            'status': "TEXT NOT NULL DEFAULT 'EM_ANDAMENTO'",
            'ativo': 'INTEGER NOT NULL DEFAULT 1',
        },
        'patrimonio': {
            'acumulado': 'INTEGER DEFAULT 0',
            'classe_investimento': 'TEXT',
            'saldo_devedor': 'INTEGER DEFAULT 0',
            'ativo': 'INTEGER NOT NULL DEFAULT 1',
            'data_atualizacao': 'TEXT',
            'prazo_projeto': 'TEXT',
            'ano_alvo': 'INTEGER',
        },
        'patrimonio_snapshots': {
            'total_ativos': 'INTEGER NOT NULL DEFAULT 0',
            'total_passivos': 'INTEGER NOT NULL DEFAULT 0',
            'patrimonio_liquido': 'INTEGER NOT NULL DEFAULT 0',
            'total_fixa': 'INTEGER NOT NULL DEFAULT 0',
            'total_variavel': 'INTEGER NOT NULL DEFAULT 0',
            'pct_variavel': 'REAL NOT NULL DEFAULT 0',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_inicial': {
            'data_base': 'TEXT',
            'conta_principal_id': 'INTEGER',
            'etapa_contas_concluida': 'INTEGER NOT NULL DEFAULT 0',
            'etapa_cartoes_concluida': 'INTEGER NOT NULL DEFAULT 0',
            'etapa_recorrencias_concluida': 'INTEGER NOT NULL DEFAULT 0',
            'etapa_contratos_concluida': 'INTEGER NOT NULL DEFAULT 0',
            'etapa_patrimonio_concluida': 'INTEGER NOT NULL DEFAULT 0',
            'revisao_concluida': 'INTEGER NOT NULL DEFAULT 0',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            'updated_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_contas_snapshot': {
            'conta_nome': 'TEXT',
            'data_base': 'TEXT',
            'saldo_inicial': 'INTEGER NOT NULL DEFAULT 0',
            'saldo_disponivel': 'INTEGER NOT NULL DEFAULT 0',
            'is_principal': 'INTEGER NOT NULL DEFAULT 0',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_cartoes_snapshot': {
            'cartao_nome': 'TEXT',
            'conta_id': 'INTEGER',
            'conta_nome': 'TEXT',
            'data_base': 'TEXT',
            'mes_fatura_aberta': 'TEXT',
            'limite_total': 'INTEGER NOT NULL DEFAULT 0',
            'limite_utilizado': 'INTEGER NOT NULL DEFAULT 0',
            'fatura_aberta': 'INTEGER NOT NULL DEFAULT 0',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_recorrentes_snapshot': {
            'descricao': 'TEXT',
            'valor': 'INTEGER NOT NULL DEFAULT 0',
            'natureza': 'TEXT',
            'frequencia': 'TEXT',
            'proxima_execucao': 'TEXT',
            'meio_pagamento': 'TEXT',
            'meio_label': 'TEXT',
            'categoria_nome': 'TEXT',
            'subcategoria_nome': 'TEXT',
            'status_mes': 'TEXT',
            'data_base': 'TEXT',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_financiamentos_snapshot': {
            'nome': 'TEXT',
            'data_base': 'TEXT',
            'parcela_atual': 'INTEGER NOT NULL DEFAULT 0',
            'parcelas_total': 'INTEGER NOT NULL DEFAULT 0',
            'saldo_devedor_snapshot': 'INTEGER NOT NULL DEFAULT 0',
            'status': 'TEXT',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_consorcios_snapshot': {
            'nome': 'TEXT',
            'data_base': 'TEXT',
            'parcela_atual': 'INTEGER NOT NULL DEFAULT 0',
            'total_parcelas': 'INTEGER NOT NULL DEFAULT 0',
            'valor_credito': 'INTEGER NOT NULL DEFAULT 0',
            'contemplado': 'INTEGER NOT NULL DEFAULT 0',
            'status': 'TEXT',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_dividas_snapshot': {
            'descricao': 'TEXT',
            'instituicao': 'TEXT',
            'saldo_devedor': 'INTEGER NOT NULL DEFAULT 0',
            'status': 'TEXT',
            'data_base': 'TEXT',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
        'implantacao_patrimonio_snapshot': {
            'tipo': 'TEXT',
            'descricao': 'TEXT',
            'instituicao': 'TEXT',
            'valor_referencia': 'INTEGER NOT NULL DEFAULT 0',
            'acumulado': 'INTEGER NOT NULL DEFAULT 0',
            'classe_investimento': 'TEXT',
            'prazo_projeto': 'TEXT',
            'ano_alvo': 'INTEGER',
            'data_base': 'TEXT',
            'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
        },
    }
    for table, cols in compatibility_cols.items():
        for col, definition in cols.items():
            _ensure_column_logged(conn, table, col, definition)

    try:
        conn.execute("UPDATE categorias SET ativo = 1 WHERE ativo IS NULL")
    except Exception:
        pass
    try:
        conn.execute("UPDATE subcategorias SET ativo = 1 WHERE ativo IS NULL")
    except Exception:
        pass
    try:
        conn.execute("UPDATE cartoes SET ativo = 1 WHERE ativo IS NULL")
    except Exception:
        pass
    try:
        conn.execute("UPDATE lancamentos SET compartilhada = 0 WHERE compartilhada IS NULL")
        conn.execute("UPDATE lancamentos SET parcelas = 1 WHERE parcelas IS NULL OR parcelas <= 0")
        conn.execute("UPDATE lancamentos SET realizado = 'SIM' WHERE realizado IS NULL OR TRIM(realizado) = ''")
        conn.execute("UPDATE lancamentos SET recorrente = 0 WHERE recorrente IS NULL")
    except Exception:
        pass
    try:
        conn.execute("UPDATE recorrentes SET ativo = 1 WHERE ativo IS NULL")
        conn.execute("UPDATE recorrentes SET debito_automatico = 0 WHERE debito_automatico IS NULL")
        conn.execute("UPDATE recorrentes SET frequencia = 'mensal' WHERE frequencia IS NULL OR TRIM(frequencia) = ''")
    except Exception:
        pass
    try:
        conn.execute("UPDATE financiamentos SET status='EM_ANDAMENTO' WHERE status IS NULL OR TRIM(status)=''")
        conn.execute("UPDATE financiamentos SET ativo=1 WHERE ativo IS NULL")
    except Exception:
        pass
    try:
        conn.execute("UPDATE consorcios SET status='EM_ANDAMENTO' WHERE status IS NULL OR TRIM(status)=''")
        conn.execute("UPDATE consorcios SET ativo=1 WHERE ativo IS NULL")
    except Exception:
        pass

    idx_sqls = [
        "CREATE INDEX IF NOT EXISTS idx_impl_contas_uid ON implantacao_contas_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_cartoes_uid ON implantacao_cartoes_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_rec_uid ON implantacao_recorrentes_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_fin_uid ON implantacao_financiamentos_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_con_uid ON implantacao_consorcios_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_div_uid ON implantacao_dividas_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_pat_uid ON implantacao_patrimonio_snapshot(usuario_id)",
    ]
    for sql in idx_sqls:
        conn.execute(sql)


def iniciar_banco_automatico() -> None:
    maybe_migrar_para_centavos()
    with get_db_connection() as conn:
        _ensure_meta(conn)
        _ensure_schema_version_table(conn)
        if _get_schema_version(conn) < 2:
            _set_schema_version(conn, 2)
        priority_tables_monitored = {
            table: _table_exists(conn, table)
            for table in [
                'cartoes',
                'recorrentes',
                'financiamentos',
                'consorcios',
                'patrimonio',
                'patrimonio_snapshots',
                'implantacao_inicial',
                'implantacao_contas_snapshot',
                'implantacao_cartoes_snapshot',
                'implantacao_recorrentes_snapshot',
                'implantacao_financiamentos_snapshot',
                'implantacao_consorcios_snapshot',
                'implantacao_dividas_snapshot',
                'implantacao_patrimonio_snapshot',
            ]
        }
            
        conn.execute("CREATE TABLE IF NOT EXISTS usuarios (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, email TEXT UNIQUE NOT NULL, senha TEXT NOT NULL, casa_id TEXT);")
        conn.execute("CREATE TABLE IF NOT EXISTS casas (id TEXT PRIMARY KEY, nome TEXT, codigo TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')));")
        conn.execute("CREATE TABLE IF NOT EXISTS contas (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, saldo_inicial INTEGER NOT NULL DEFAULT 0, saldo_atual INTEGER NOT NULL DEFAULT 0, usuario_id INTEGER NOT NULL, compartilhada INTEGER DEFAULT 0, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS cartoes (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, limite INTEGER NOT NULL DEFAULT 0, dia_fechamento INTEGER NOT NULL, dia_vencimento INTEGER NOT NULL, id_conta INTEGER NOT NULL, usuario_id INTEGER NOT NULL, FOREIGN KEY (id_conta) REFERENCES contas(id) ON DELETE RESTRICT, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS categorias (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, tipo TEXT NOT NULL CHECK(tipo IN ('Receita','Despesa')), usuario_id INTEGER, ativo INTEGER DEFAULT 1);")
        conn.execute("CREATE TABLE IF NOT EXISTS subcategorias (id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT NOT NULL, id_categoria INTEGER NOT NULL, usuario_id INTEGER, ativo INTEGER DEFAULT 1, FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS lancamentos (id INTEGER PRIMARY KEY AUTOINCREMENT, valor INTEGER NOT NULL, descricao TEXT NOT NULL, data_competencia TEXT NOT NULL, id_categoria INTEGER, id_subcategoria INTEGER, meio_pagamento TEXT NOT NULL, ano_mes_fatura TEXT, ano_mes_ciclo TEXT, usuario_id INTEGER NOT NULL, casa_id TEXT, compartilhada INTEGER DEFAULT 0, parcelas INTEGER DEFAULT 1, vencimento TEXT, data_pagamento TEXT, realizado TEXT DEFAULT 'SIM', grupo_parcelas TEXT, parcela_atual INTEGER, parcelas_total INTEGER, fingerprint TEXT, cliente_fornecedor TEXT, FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS recorrentes (id INTEGER PRIMARY KEY AUTOINCREMENT, descricao TEXT NOT NULL, valor INTEGER NOT NULL, dia_vencimento INTEGER NOT NULL, meio_pagamento TEXT NOT NULL, id_categoria INTEGER, id_subcategoria INTEGER, usuario_id INTEGER NOT NULL, ativo INTEGER DEFAULT 1, FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS recorrentes_execucoes (id INTEGER PRIMARY KEY AUTOINCREMENT, recorrente_id INTEGER NOT NULL, ano_mes TEXT NOT NULL, lancamento_id INTEGER NOT NULL, usuario_id INTEGER NOT NULL, UNIQUE(recorrente_id, ano_mes, usuario_id), FOREIGN KEY (recorrente_id) REFERENCES recorrentes(id) ON DELETE CASCADE, FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE CASCADE, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS transferencias (id INTEGER PRIMARY KEY AUTOINCREMENT, data_competencia TEXT NOT NULL, valor INTEGER NOT NULL, descricao TEXT NOT NULL, conta_origem INTEGER NOT NULL, conta_destino INTEGER NOT NULL, tag TEXT UNIQUE, usuario_id INTEGER NOT NULL, FOREIGN KEY (conta_origem) REFERENCES contas(id) ON DELETE RESTRICT, FOREIGN KEY (conta_destino) REFERENCES contas(id) ON DELETE RESTRICT, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS pagamentos_fatura (id INTEGER PRIMARY KEY AUTOINCREMENT, cartao_id INTEGER NOT NULL, ano_mes TEXT NOT NULL, conta_id INTEGER NOT NULL, valor INTEGER NOT NULL, data_pagamento TEXT NOT NULL, tag TEXT UNIQUE, usuario_id INTEGER NOT NULL, UNIQUE(cartao_id, ano_mes, usuario_id), FOREIGN KEY (cartao_id) REFERENCES cartoes(id) ON DELETE RESTRICT, FOREIGN KEY (conta_id) REFERENCES contas(id) ON DELETE RESTRICT, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS configuracoes (usuario_id INTEGER PRIMARY KEY, reserva_meses INTEGER NOT NULL DEFAULT 6, incluir_pendentes_orcamento INTEGER NOT NULL DEFAULT 1, alerta_vencimentos_dias INTEGER NOT NULL DEFAULT 7, alerta_orcamento_pct INTEGER NOT NULL DEFAULT 90, alerta_limite_cartao_pct INTEGER NOT NULL DEFAULT 85, importar_auto_criar INTEGER NOT NULL DEFAULT 1, importar_inverter_sinal INTEGER NOT NULL DEFAULT 0, importar_cartao_pendente INTEGER NOT NULL DEFAULT 1, ai_habilitada INTEGER NOT NULL DEFAULT 0, ai_provider TEXT NOT NULL DEFAULT 'off', ai_model TEXT NOT NULL DEFAULT '', ai_scope TEXT NOT NULL DEFAULT 'aggregates', FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        
        conn.execute("CREATE TABLE IF NOT EXISTS orcamentos (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL, ano_mes TEXT NOT NULL, id_categoria INTEGER NOT NULL, id_subcategoria INTEGER, valor INTEGER NOT NULL DEFAULT 0, UNIQUE(usuario_id, ano_mes, id_categoria, id_subcategoria), FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE, FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE CASCADE, FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE CASCADE);")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_orcamento_cat_mes ON orcamentos(usuario_id, ano_mes, id_categoria) WHERE id_subcategoria IS NULL;")
        conn.execute("""
            DELETE FROM orcamentos
            WHERE id_subcategoria IS NULL
              AND id NOT IN (
                SELECT MAX(id)
                FROM orcamentos
                WHERE id_subcategoria IS NULL
                GROUP BY usuario_id, ano_mes, id_categoria
              );
        """)
        
        conn.execute("CREATE TABLE IF NOT EXISTS regras_categorizacao (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL, prioridade INTEGER NOT NULL DEFAULT 100, campo TEXT NOT NULL DEFAULT 'descricao' CHECK(campo IN ('descricao','cliente_fornecedor')), operador TEXT NOT NULL DEFAULT 'contains' CHECK(operador IN ('contains','startswith','regex')), padrao TEXT NOT NULL, id_categoria INTEGER, id_subcategoria INTEGER, ativo INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')), FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE, FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL);")
        conn.execute("CREATE TABLE IF NOT EXISTS importacoes (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')), nome_arquivo TEXT, tipo_arquivo TEXT, meio_pagamento TEXT NOT NULL, itens_total INTEGER NOT NULL DEFAULT 0, itens_novos INTEGER NOT NULL DEFAULT 0, itens_duplicados INTEGER NOT NULL DEFAULT 0, itens_importados INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'draft', FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS extrato_itens (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL, importacao_id INTEGER NOT NULL, data TEXT NOT NULL, descricao TEXT NOT NULL, cliente_fornecedor TEXT, valor INTEGER NOT NULL, fingerprint TEXT NOT NULL, duplicado INTEGER NOT NULL DEFAULT 0, aplicado INTEGER NOT NULL DEFAULT 0, ignorado INTEGER NOT NULL DEFAULT 0, lancamento_id INTEGER, id_categoria INTEGER, id_subcategoria INTEGER, created_at TEXT NOT NULL DEFAULT (datetime('now')), UNIQUE(usuario_id, fingerprint), FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE, FOREIGN KEY (importacao_id) REFERENCES importacoes(id) ON DELETE CASCADE, FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE SET NULL, FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL, FOREIGN KEY (id_subcategoria) REFERENCES subcategorias(id) ON DELETE SET NULL);")
        conn.execute("CREATE TABLE IF NOT EXISTS patrimonio_snapshots (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL, ano_mes TEXT NOT NULL, total_ativos INTEGER NOT NULL, total_passivos INTEGER NOT NULL, patrimonio_liquido INTEGER NOT NULL, total_fixa INTEGER NOT NULL, total_variavel INTEGER NOT NULL, pct_variavel REAL NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')), UNIQUE(usuario_id, ano_mes), FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")
        conn.execute("CREATE TABLE IF NOT EXISTS patrimonio (id INTEGER PRIMARY KEY AUTOINCREMENT, tipo TEXT NOT NULL, descricao TEXT NOT NULL, instituicao TEXT, valor INTEGER NOT NULL, acumulado INTEGER DEFAULT 0, classe_investimento TEXT, saldo_devedor INTEGER DEFAULT 0, ativo INTEGER NOT NULL DEFAULT 1, data_atualizacao TEXT, prazo_projeto TEXT, ano_alvo INTEGER, usuario_id INTEGER NOT NULL, FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE);")

        ensure_defensive_schema_compatibility(conn)
        for _tbl, _already_exists in priority_tables_monitored.items():
            if not _already_exists and _table_exists(conn, _tbl):
                registrar_fallback_schema(
                    f"auto-table:{_tbl}",
                    f"Tabela criada automaticamente: {_tbl}",
                    level="info",
                )

        conn.execute("CREATE INDEX IF NOT EXISTS idx_regras_user ON regras_categorizacao(usuario_id, ativo, prioridade);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_desc ON ia_categorizacao_feedback(usuario_id, descricao_hash, meio_pagamento);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_oper_desc ON ia_operacional_feedback(usuario_id, descricao_hash);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_imp_user ON importacoes(usuario_id, created_at);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_extrato_imp ON extrato_itens(importacao_id, duplicado, aplicado);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pat_snap_user ON patrimonio_snapshots(usuario_id, ano_mes);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_user_date ON lancamentos(usuario_id, data_competencia);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_meio ON lancamentos(meio_pagamento);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_fingerprint ON lancamentos(usuario_id, fingerprint);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_casa ON lancamentos(casa_id, compartilhada);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_usuarios_casa ON usuarios(casa_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_casas_codigo ON casas(codigo);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rec_user ON recorrentes(usuario_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trf_user_date ON transferencias(usuario_id, data_competencia);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_pat_user_tipo ON patrimonio(usuario_id, tipo);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orc_user_mes ON orcamentos(usuario_id, ano_mes);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_orc_cat ON orcamentos(id_categoria, id_subcategoria);")

        legacy_add = {
            "categorias": {"ativo": "INTEGER DEFAULT 1"},
            "subcategorias": {"ativo": "INTEGER DEFAULT 1"},
            "configuracoes": {"ai_habilitada": "INTEGER NOT NULL DEFAULT 0", "ai_provider": "TEXT NOT NULL DEFAULT 'off'", "ai_model": "TEXT NOT NULL DEFAULT ''", "ai_scope": "TEXT NOT NULL DEFAULT 'aggregates'"},
            "ia_categorizacao_feedback": {
                "canal": "TEXT NOT NULL DEFAULT ''",
                "total_confirmacoes": "INTEGER NOT NULL DEFAULT 0",
                "total_correcoes": "INTEGER NOT NULL DEFAULT 0"
            },
            "ia_operacional_feedback": {
                "canal": "TEXT NOT NULL DEFAULT ''",
                "total_confirmacoes": "INTEGER NOT NULL DEFAULT 0",
                "total_correcoes": "INTEGER NOT NULL DEFAULT 0"
            },
        }
                
        for tabela, cols in legacy_add.items():
            for col, coltype in cols.items():
                if not _col_exists(conn, tabela, col):
                    if not (_validar_identificador(tabela) and _validar_identificador(col)):
                        _logger_db.warning("[Migração] Identificador inválido ignorado: %s.%s", tabela, col)
                        continue
                    try:
                        conn.execute(f"ALTER TABLE {tabela} ADD COLUMN {col} {coltype};")
                    except sqlite3.OperationalError as _e:
                        _log.warning('[database] Erro em conn.execute(fALTER TABLE {tabela} ADD COLUMN {col: %s', _e)
                        if "duplicate column name" not in str(_e).lower():
                            _logger_db.warning("[Migração] Erro ao adicionar coluna %s.%s: %s", tabela, col, _e)

        if not _migration_applied(conn, 1):
            try:
                if not _col_exists(conn, "usuarios", "casa_id"):
                    conn.execute("ALTER TABLE usuarios ADD COLUMN casa_id TEXT;")
            except sqlite3.OperationalError:
                pass
            _register_migration(conn, 1, "Add casa_id column to usuarios")

        if not _migration_applied(conn, 2):
            try:
                if not _col_exists(conn, "lancamentos", "casa_id"):
                    conn.execute("ALTER TABLE lancamentos ADD COLUMN casa_id TEXT;")
            except sqlite3.OperationalError:
                pass
            _register_migration(conn, 2, "Add casa_id column to lancamentos")

        conn.execute("CREATE TABLE IF NOT EXISTS casas (id TEXT PRIMARY KEY, nome TEXT, codigo TEXT UNIQUE NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')));")

        try:
            conn.execute(
                "UPDATE lancamentos SET casa_id = (SELECT casa_id FROM usuarios u WHERE u.id = lancamentos.usuario_id) "
                "WHERE compartilhada = 1 AND (casa_id IS NULL OR casa_id = '')"
            )
        except Exception:
            _log.warning('[database] Erro silencioso em: )')
            pass

        if not _migration_applied(conn, 3):
            try:
                if not _col_exists(conn, "lancamentos", "ano_mes_ciclo"):
                    conn.execute("ALTER TABLE lancamentos ADD COLUMN ano_mes_ciclo TEXT;")
            except sqlite3.OperationalError:
                pass
            _register_migration(conn, 3, "Add ano_mes_ciclo column to lancamentos")

        try:
            import sys as _sys, os as _os
            _bp_dir = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "blueprints")
            if _bp_dir not in _sys.path:
                _sys.path.insert(0, _bp_dir)
            from services import _cartao_id_from_meio, _calcular_ano_mes_ciclo
            cartoes_cfg = {int(r["id"]): int(r["dia_fechamento"] or 1) for r in conn.execute("SELECT id, dia_fechamento FROM cartoes").fetchall()}
            rows = conn.execute("SELECT id, meio_pagamento, data_competencia FROM lancamentos WHERE meio_pagamento LIKE 'cartao_%' AND (ano_mes_ciclo IS NULL OR ano_mes_ciclo = '')").fetchall()
            for r in rows:
                cid = _cartao_id_from_meio(str(r["meio_pagamento"] or ""))
                if not cid or cid not in cartoes_cfg:
                    continue
                dcomp = str(r["data_competencia"] or "")
                ym = _calcular_ano_mes_ciclo(dcomp, cartoes_cfg[cid])
                conn.execute("UPDATE lancamentos SET ano_mes_ciclo = ? WHERE id = ?", (ym, int(r["id"])))
        except Exception:
            _log.warning('[database] Erro silencioso em: conn.execute(UPDATE lancamentos SET ano_mes_ciclo ')
            pass

        if not _migration_applied(conn, 4):
            try:
                if not _col_exists(conn, "lancamentos", "notas"):
                    conn.execute("ALTER TABLE lancamentos ADD COLUMN notas TEXT;")
            except sqlite3.OperationalError:
                pass
            _register_migration(conn, 4, "Add notas column to lancamentos")

        if not _migration_applied(conn, 5):
            try:
                if not _col_exists(conn, "lancamentos", "tags"):
                    conn.execute("ALTER TABLE lancamentos ADD COLUMN tags TEXT;")
            except sqlite3.OperationalError:
                pass
            _register_migration(conn, 5, "Add tags column to lancamentos")

        if _get_schema_version(conn) < 3:
            _set_schema_version(conn, 3)

        try:
            conn.execute("UPDATE categorias SET ativo = 1 WHERE ativo IS NULL;")
            conn.execute("UPDATE subcategorias SET ativo = 1 WHERE ativo IS NULL;")
            _seed_catalog_if_needed(conn)
            _dedupe_categorias_subcategorias(conn)
        except Exception as e:
            _logger_db.warning('[schema-legacy] Erro ao consolidar categorias/subcategorias: %s', e)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                subscription TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, subscription),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_push_subs_user ON push_subscriptions(usuario_id);")

        # ── v25: Acerto de Contas (Split) ────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_membros (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                nome TEXT NOT NULL,
                email TEXT,
                usuario_ref INTEGER,
                is_usuario_principal INTEGER DEFAULT 0,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        try:
            if not _migration_applied(conn, 6):
                    try:
                        conn.execute("ALTER TABLE split_membros ADD COLUMN is_usuario_principal INTEGER DEFAULT 0;")
                    except Exception:
                        pass
                    _register_migration(conn, 6, "Add is_usuario_principal column to split_membros")
        except Exception as _e:
            _log.debug("[database] migration split_membros skip: %s", _e)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_despesas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lancamento_id INTEGER,
                descricao TEXT NOT NULL,
                valor_total INTEGER NOT NULL,
                data_competencia TEXT NOT NULL,
                id_categoria INTEGER,
                pago_por INTEGER NOT NULL,
                usuario_id INTEGER NOT NULL,
                grupo_id INTEGER,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE SET NULL,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
                FOREIGN KEY (id_categoria) REFERENCES categorias(id) ON DELETE SET NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS split_divisoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                despesa_id INTEGER NOT NULL,
                membro_id INTEGER NOT NULL,
                valor INTEGER NOT NULL,
                percentual REAL,
                pago INTEGER DEFAULT 0,
                data_pagamento TEXT,
                FOREIGN KEY (despesa_id) REFERENCES split_despesas(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_split_despesas_user ON split_despesas(usuario_id, data_competencia);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_split_divisoes_desp ON split_divisoes(despesa_id);")

        # ── v25: Envelopes / Carteiras Virtuais ──────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS envelopes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL,
                descricao TEXT,
                valor_meta INTEGER DEFAULT 0,
                cor TEXT DEFAULT '#FF385C',
                icone TEXT DEFAULT '📦',
                usuario_id INTEGER NOT NULL,
                ativo INTEGER DEFAULT 1,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS envelope_alocacoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                envelope_id INTEGER NOT NULL,
                lancamento_id INTEGER,
                descricao TEXT,
                valor INTEGER NOT NULL,
                data TEXT NOT NULL,
                usuario_id INTEGER NOT NULL,
                FOREIGN KEY (envelope_id) REFERENCES envelopes(id) ON DELETE CASCADE,
                FOREIGN KEY (lancamento_id) REFERENCES lancamentos(id) ON DELETE SET NULL,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_envelopes_user ON envelopes(usuario_id, ativo);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_env_aloc_env ON envelope_alocacoes(envelope_id, usuario_id);")

        # ── v26: Log de auditoria ─────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                acao TEXT NOT NULL,
                tabela TEXT,
                registro_id INTEGER,
                detalhes TEXT,
                ip TEXT,
                user_agent TEXT,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(usuario_id, criado_em);")

        # ── v26: Notificações in-app ──────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notificacoes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                tipo TEXT NOT NULL,
                titulo TEXT NOT NULL,
                mensagem TEXT NOT NULL,
                url TEXT,
                lida INTEGER DEFAULT 0,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_notif_user ON notificacoes(usuario_id, lida, criado_em);")

        # ── v26: Histórico de score financeiro ────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS score_historico (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                ano_mes TEXT NOT NULL,
                score INTEGER NOT NULL,
                nivel TEXT NOT NULL,
                receitas INTEGER DEFAULT 0,
                despesas INTEGER DEFAULT 0,
                UNIQUE(usuario_id, ano_mes),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)

        # ── v26: 2FA ──────────────────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS usuario_2fa (
                usuario_id INTEGER PRIMARY KEY,
                secret TEXT NOT NULL,
                ativo INTEGER DEFAULT 0,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)

        # ── v26: Tokens de recuperação de senha ───────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS senha_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                token TEXT NOT NULL UNIQUE,
                usado INTEGER DEFAULT 0,
                expira_em TEXT NOT NULL,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)

        _v26_cols = [
            ("ALTER TABLE configuracoes ADD COLUMN tema_cor TEXT DEFAULT 'coral'"),
            ("ALTER TABLE configuracoes ADD COLUMN dashboard_widgets TEXT DEFAULT 'saldo,burnrate,orcamento,metas,patrimonio,score,assinaturas'"),
            ("ALTER TABLE configuracoes ADD COLUMN notif_semanal INTEGER DEFAULT 1"),
            ("ALTER TABLE configuracoes ADD COLUMN moeda_padrao TEXT DEFAULT 'BRL'"),
            ("ALTER TABLE lancamentos ADD COLUMN moeda TEXT DEFAULT 'BRL'"),
            ("ALTER TABLE lancamentos ADD COLUMN valor_original INTEGER"),
            ("ALTER TABLE lancamentos ADD COLUMN taxa_cambio REAL DEFAULT 1.0"),
        ]
        for _sql in _v26_cols:
            try: conn.execute(_sql)
            except Exception as _e: _log.debug("[database] migration sql skip: %s", _e)

        # ── v26: Tabela de metas e aportes ────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS metas (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id      INTEGER NOT NULL,
                nome            TEXT    NOT NULL,
                descricao       TEXT,
                valor_alvo      INTEGER NOT NULL DEFAULT 0,
                valor_atual     INTEGER NOT NULL DEFAULT 0,
                data_prazo      TEXT,
                icone           TEXT    DEFAULT '🎯',
                cor             TEXT    DEFAULT 'info',
                ativa           INTEGER NOT NULL DEFAULT 1,
                created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS metas_aportes (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                meta_id     INTEGER NOT NULL,
                usuario_id  INTEGER NOT NULL,
                valor       INTEGER NOT NULL,
                data        TEXT    NOT NULL,
                nota        TEXT,
                FOREIGN KEY (meta_id)    REFERENCES metas(id) ON DELETE CASCADE,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS metas_aportes_auto (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                meta_id INTEGER NOT NULL,
                usuario_id INTEGER NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'fixo',
                valor INTEGER,
                percentual REAL,
                ativo INTEGER DEFAULT 1,
                FOREIGN KEY (meta_id) REFERENCES metas(id) ON DELETE CASCADE,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)

        # ── v27: Telegram Bot ─────────────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS telegram_usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL UNIQUE,
                usuario_id INTEGER NOT NULL,
                ativo INTEGER DEFAULT 1,
                notif_vencimentos INTEGER DEFAULT 1,
                notif_orcamento INTEGER DEFAULT 1,
                notif_semanal INTEGER DEFAULT 1,
                notif_lancamento INTEGER DEFAULT 0,
                vinculado_em TEXT NOT NULL DEFAULT (datetime('now')),
                ultimo_comando TEXT,
                ultimo_comando_em TEXT,
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_telegram_usuario ON telegram_usuarios(usuario_id);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_telegram_chat ON telegram_usuarios(chat_id);")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS telegram_codigos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                codigo TEXT NOT NULL UNIQUE,
                usado INTEGER DEFAULT 0,
                criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS telegram_estados (
                chat_id TEXT PRIMARY KEY,
                estado TEXT NOT NULL,
                dados TEXT,
                criado_em TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)

        # NOVIDADE: A tabela de pendentes que criámos no telegram_bot.py (Stateless)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS telegram_pendentes (
                id TEXT PRIMARY KEY,
                dados TEXT,
                criado_em TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)

        conn.commit()

        _v34_cols = [
            "ALTER TABLE usuarios ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE usuarios ADD COLUMN ativo INTEGER NOT NULL DEFAULT 1",
            "ALTER TABLE recorrentes ADD COLUMN debito_automatico INTEGER NOT NULL DEFAULT 0",
        ]
        for _sql in _v34_cols:
            try:
                conn.execute(_sql)
            except Exception as _e:
                _log.debug("[database] migration v34 skip: %s", _e)

        try:
            admin_existe = conn.execute("SELECT 1 FROM usuarios WHERE is_admin = 1 LIMIT 1").fetchone()
            if not admin_existe:
                primeiro = conn.execute("SELECT id FROM usuarios ORDER BY id ASC LIMIT 1").fetchone()
                if primeiro:
                    conn.execute("UPDATE usuarios SET is_admin = 1 WHERE id = ?", (primeiro["id"],))
        except Exception as _e:
            _log.debug("[database] migration admin set skip: %s", _e)

        conn.commit()

        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_data ON lancamentos(data_competencia);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_desc ON lancamentos(descricao);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_cat ON lancamentos(id_categoria, data_competencia);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lanc_realizado ON lancamentos(usuario_id, realizado, data_competencia);")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_extrato_fp ON extrato_itens(usuario_id, fingerprint);")

        try:
            conn.execute(
                "UPDATE configuracoes SET ai_model = 'gemini-3.1-flash-lite-preview' "
                "WHERE (ai_model IN ('gemini-1.5-flash', 'gemini-1.5-flash-latest', "
                "'gemini-1.5-pro', 'gemini-pro', 'gemini-2.0-flash-lite', 'gemini-2.0-flash-lite-001', 'gemini-2.0-flash', 'gemini-2.5-flash-lite')) "
                "AND ai_provider = 'gemini'"
            )
        except Exception as _e:
            _log.warning("[database] migration gemini model: %s", _e)

        try:
            conn.execute(
                "UPDATE configuracoes SET ai_model = 'claude-haiku-4-5-20251001' "
                "WHERE ai_model IN ('claude-3-haiku-20240307', 'claude-3-haiku', "
                "'claude-3-sonnet-20240229', 'claude-3-opus-20240229') "
                "AND ai_provider = 'anthropic'"
            )
        except Exception as _e:
            _log.warning("[database] migration claude model: %s", _e)

        _v42_cols = [
            "ALTER TABLE lancamentos ADD COLUMN recorrente INTEGER DEFAULT 0",
            "ALTER TABLE lancamentos ADD COLUMN periodicidade TEXT",
        ]
        for _sql in _v42_cols:
            try: conn.execute(_sql)
            except Exception as _e: _log.debug("[database] v42 col skip: %s", _e)

        # NOVO-RECORR-001 (v50): Suporte a recorrências semanal e anual
        _v50_cols = [
            "ALTER TABLE recorrentes ADD COLUMN frequencia TEXT NOT NULL DEFAULT 'mensal'",
            "ALTER TABLE recorrentes ADD COLUMN mes_vencimento INTEGER DEFAULT NULL",
            "ALTER TABLE recorrentes ADD COLUMN dia_semana INTEGER DEFAULT NULL",
        ]
        for _sql in _v50_cols:
            try: conn.execute(_sql)
            except Exception as _e: _log.debug("[database] v50 recorrentes col skip: %s", _e)

        conn.commit()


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
        conn.execute("""
            CREATE TABLE IF NOT EXISTS implantacao_recorrentes_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                recorrente_id INTEGER NOT NULL,
                descricao TEXT NOT NULL,
                valor INTEGER NOT NULL DEFAULT 0,
                natureza TEXT,
                frequencia TEXT,
                proxima_execucao TEXT,
                meio_pagamento TEXT,
                meio_label TEXT,
                categoria_nome TEXT,
                subcategoria_nome TEXT,
                status_mes TEXT,
                data_base TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, recorrente_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS implantacao_financiamentos_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                financiamento_id INTEGER NOT NULL,
                nome TEXT NOT NULL,
                data_base TEXT NOT NULL,
                parcela_atual INTEGER NOT NULL DEFAULT 0,
                parcelas_total INTEGER NOT NULL DEFAULT 0,
                saldo_devedor_snapshot INTEGER NOT NULL DEFAULT 0,
                status TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, financiamento_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS implantacao_consorcios_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                consorcio_id INTEGER NOT NULL,
                nome TEXT NOT NULL,
                data_base TEXT NOT NULL,
                parcela_atual INTEGER NOT NULL DEFAULT 0,
                total_parcelas INTEGER NOT NULL DEFAULT 0,
                valor_credito INTEGER NOT NULL DEFAULT 0,
                contemplado INTEGER NOT NULL DEFAULT 0,
                status TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, consorcio_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS implantacao_dividas_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                patrimonio_id INTEGER NOT NULL,
                descricao TEXT NOT NULL,
                instituicao TEXT,
                saldo_devedor INTEGER NOT NULL DEFAULT 0,
                status TEXT,
                data_base TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, patrimonio_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS implantacao_patrimonio_snapshot (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                patrimonio_id INTEGER NOT NULL,
                tipo TEXT NOT NULL,
                descricao TEXT NOT NULL,
                instituicao TEXT,
                valor_referencia INTEGER NOT NULL DEFAULT 0,
                acumulado INTEGER NOT NULL DEFAULT 0,
                classe_investimento TEXT,
                prazo_projeto TEXT,
                ano_alvo INTEGER,
                data_base TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, patrimonio_id),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_contas_uid ON implantacao_contas_snapshot(usuario_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_cartoes_uid ON implantacao_cartoes_snapshot(usuario_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_rec_uid ON implantacao_recorrentes_snapshot(usuario_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_fin_uid ON implantacao_financiamentos_snapshot(usuario_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_con_uid ON implantacao_consorcios_snapshot(usuario_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_div_uid ON implantacao_dividas_snapshot(usuario_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_impl_pat_uid ON implantacao_patrimonio_snapshot(usuario_id)")

        _schema_patches = {
            'cartoes': {
                'ativo': 'INTEGER DEFAULT 1',
            },
            'patrimonio': {
                'ativo': 'INTEGER NOT NULL DEFAULT 1',
            },
            'implantacao_contas_snapshot': {
                'conta_nome': 'TEXT',
                'data_base': 'TEXT',
                'saldo_inicial': 'INTEGER NOT NULL DEFAULT 0',
                'saldo_disponivel': 'INTEGER NOT NULL DEFAULT 0',
                'is_principal': 'INTEGER NOT NULL DEFAULT 0',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
            'implantacao_cartoes_snapshot': {
                'cartao_nome': 'TEXT',
                'conta_id': 'INTEGER',
                'conta_nome': 'TEXT',
                'data_base': 'TEXT',
                'mes_fatura_aberta': 'TEXT',
                'limite_total': 'INTEGER NOT NULL DEFAULT 0',
                'limite_utilizado': 'INTEGER NOT NULL DEFAULT 0',
                'fatura_aberta': 'INTEGER NOT NULL DEFAULT 0',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
            'implantacao_recorrentes_snapshot': {
                'descricao': 'TEXT',
                'valor': 'INTEGER NOT NULL DEFAULT 0',
                'natureza': 'TEXT',
                'frequencia': 'TEXT',
                'proxima_execucao': 'TEXT',
                'meio_pagamento': 'TEXT',
                'meio_label': 'TEXT',
                'categoria_nome': 'TEXT',
                'subcategoria_nome': 'TEXT',
                'status_mes': 'TEXT',
                'data_base': 'TEXT',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
            'implantacao_financiamentos_snapshot': {
                'nome': 'TEXT',
                'data_base': 'TEXT',
                'parcela_atual': 'INTEGER NOT NULL DEFAULT 0',
                'parcelas_total': 'INTEGER NOT NULL DEFAULT 0',
                'saldo_devedor_snapshot': 'INTEGER NOT NULL DEFAULT 0',
                'status': 'TEXT',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
            'implantacao_consorcios_snapshot': {
                'nome': 'TEXT',
                'data_base': 'TEXT',
                'parcela_atual': 'INTEGER NOT NULL DEFAULT 0',
                'total_parcelas': 'INTEGER NOT NULL DEFAULT 0',
                'valor_credito': 'INTEGER NOT NULL DEFAULT 0',
                'contemplado': 'INTEGER NOT NULL DEFAULT 0',
                'status': 'TEXT',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
            'implantacao_dividas_snapshot': {
                'descricao': 'TEXT',
                'instituicao': 'TEXT',
                'saldo_devedor': 'INTEGER NOT NULL DEFAULT 0',
                'status': 'TEXT',
                'data_base': 'TEXT',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
            'implantacao_patrimonio_snapshot': {
                'tipo': 'TEXT',
                'descricao': 'TEXT',
                'instituicao': 'TEXT',
                'valor_referencia': 'INTEGER NOT NULL DEFAULT 0',
                'acumulado': 'INTEGER NOT NULL DEFAULT 0',
                'classe_investimento': 'TEXT',
                'prazo_projeto': 'TEXT',
                'ano_alvo': 'INTEGER',
                'data_base': 'TEXT',
                'created_at': "TEXT NOT NULL DEFAULT (datetime('now'))",
            },
        }
        for _table, _cols in _schema_patches.items():
            for _col, _sqltype in _cols.items():
                _ensure_column_logged(conn, _table, _col, _sqltype)

        conn.commit()

# ── v37-patch: Garantir colunas críticas de telegram_usuarios ─────────────────
# Usuários que instalaram antes da v27 podem não ter as colunas de notificações.
def _ensure_telegram_schema():
    """Garante que a tabela telegram_usuarios tenha todas as colunas necessárias."""
    _telegram_cols = [
        ("telegram_usuarios", "notif_vencimentos",   "INTEGER DEFAULT 1"),
        ("telegram_usuarios", "notif_orcamento",     "INTEGER DEFAULT 1"),
        ("telegram_usuarios", "notif_semanal",       "INTEGER DEFAULT 1"),
        ("telegram_usuarios", "notif_lancamento",    "INTEGER DEFAULT 0"),
        ("telegram_usuarios", "ultimo_comando",      "TEXT"),
        ("telegram_usuarios", "ultimo_comando_em",   "TEXT"),
    ]
    try:
        with get_db_connection() as conn:
            if not _table_exists(conn, "telegram_usuarios"):
                return
            for _tbl, _col, _ctype in _telegram_cols:
                if not _col_exists(conn, _tbl, _col):
                    try:
                        conn.execute(f"ALTER TABLE {_tbl} ADD COLUMN {_col} {_ctype};")
                        _logger_db.info("[v37-patch] Coluna adicionada: %s.%s", _tbl, _col)
                    except Exception as _e:
                        _log.warning('[database] Erro em _logger_db.info([v37-patch] Coluna adicionada: %s.: %s', _e)
                        if "duplicate column name" not in str(_e).lower():
                            _logger_db.warning("[v37-patch] Erro em %s.%s: %s", _tbl, _col, _e)
            conn.commit()
    except Exception as _e:
        _log.warning('[database] Erro em conn.commit(): %s', _e)
        _logger_db.error("[v37-patch] Erro ao garantir schema telegram: %s", _e)
