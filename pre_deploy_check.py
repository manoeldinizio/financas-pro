#!/usr/bin/env python3
"""
pre_deploy_check.py — FinancasPro
Executa verificações essenciais antes de qualquer deploy.
Use: python3 pre_deploy_check.py
Retorna exit code 1 se houver erros, 0 se estiver tudo OK.
"""
from __future__ import annotations
import sys, os, ast

ROOT = os.path.dirname(os.path.abspath(__file__))
BP   = os.path.join(ROOT, 'blueprints')
sys.path.insert(0, BP)
sys.path.insert(0, ROOT)

ERRORS:   list = []
WARNINGS: list = []

# ─── 1. Syntax check ───────────────────────────────────────────────────────
for root, dirs, files in os.walk(ROOT):
    dirs[:] = [d for d in dirs if d not in ('.git', '__pycache__', 'static', 'templates', 'node_modules')]
    for f in files:
        if not f.endswith('.py'): continue
        path = os.path.join(root, f)
        try:
            with open(path, encoding='utf-8', errors='replace') as fp:
                ast.parse(fp.read())
        except SyntaxError as e:
            ERRORS.append(f'SYNTAX  {path}:{e.lineno} — {e.msg}')

# ─── 2. Build top-level export map (includes names inside if/else at module level) ─
module_exports = {}

def _extract_names(path):
    """Coleta todos os nomes atribuídos/definidos em qualquer nível de módulo."""
    with open(path, encoding='utf-8', errors='replace') as fp:
        src = fp.read()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return set()
    names = set()
    def _walk_stmt(nodes):
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Assign):
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        names.add(t.id)
            elif isinstance(node, ast.AnnAssign):
                if isinstance(node.target, ast.Name):
                    names.add(node.target.id)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    names.add(alias.asname or alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.asname or alias.name)
            elif isinstance(node, (ast.If, ast.Try, ast.With)):
                # walk into branches so conditional assignments are found
                for attr in ('body', 'orelse', 'handlers', 'finalbody'):
                    _walk_stmt(getattr(node, attr, []))
                if hasattr(node, 'handlers'):
                    for h in node.handlers:
                        _walk_stmt(h.body)
    _walk_stmt(tree.body)
    return names

for f in os.listdir(BP):
    if f.endswith('.py'):
        module_exports[f.replace('.py', '')] = _extract_names(os.path.join(BP, f))

for f in ['database', 'models', 'settings', 'constants']:
    path = os.path.join(ROOT, f + '.py')
    if os.path.exists(path):
        module_exports[f] = _extract_names(path)

# ─── 3. Static import cross-check (top-level imports only) ─────────────────
check_files = (
    [os.path.join(BP, f) for f in os.listdir(BP) if f.endswith('.py')]
    + [os.path.join(ROOT, 'app.py')]
)
for path in check_files:
    fname = os.path.basename(path)
    with open(path, encoding='utf-8', errors='replace') as fp:
        src = fp.read()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        continue
    for node in tree.body:   # top-level only — não inclui lazy imports dentro de funções
        if isinstance(node, ast.ImportFrom) and node.module in module_exports:
            for alias in node.names:
                name = alias.name
                if name != '*' and name not in module_exports[node.module]:
                    ERRORS.append(f'IMPORT  {fname}:{node.lineno} — "{name}" não encontrado em {node.module}')

# ─── 4. CRLF check ─────────────────────────────────────────────────────────
for path in check_files:
    with open(path, 'rb') as fp:
        if b'\r\n' in fp.read():
            WARNINGS.append(f'CRLF    {os.path.basename(path)} — use: sed -i "s/\\r//" arquivo.py')

# ─── 5. Report ─────────────────────────────────────────────────────────────
print()
if ERRORS:
    print(f'❌  {len(ERRORS)} ERRO(S) — DEPLOY BLOQUEADO:')
    for e in ERRORS:
        print(f'   {e}')
else:
    print('✅  Nenhum erro de import/syntax detectado. Deploy seguro.')

if WARNINGS:
    print(f'\n⚠️   {len(WARNINGS)} aviso(s):')
    for w in WARNINGS:
        print(f'   {w}')

print()
sys.exit(1 if ERRORS else 0)
