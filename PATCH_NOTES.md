# Patch UX — FinançasPro

## Escopo aplicado
- Padronização de raio/altura dos botões e campos principais.
- Busca global do header redimensionada para reduzir desproporção.
- Componente visual único para seleção de competência/mês.
- Auditoria financeira reestruturada com linguagem mais clara.
- Correção funcional do status da matriz de coerência (`OK` / `REVISAR`).
- Criação de tela dedicada para `Simular cartão`.
- Atualização da navegação para apontar o simulador para a nova rota.
- Sistema de logos de bancos/apps com ícones originais via CDN (com fallback).
- Aplicação dos logos nas telas centrais de contas, cartões, faturas e configuração.

## Arquivos incluídos
Somente arquivos modificados/criados para aplicação do patch.

## Validação executada
- `python -m py_compile app.py blueprints/*.py`
- `node --check static/icones.js`
- parse Jinja dos templates alterados

## Observação
A inicialização completa da aplicação não foi executada no container porque o ambiente não veio com a stack do projeto previamente instalada. Ainda assim, os arquivos Python, JS e templates alterados passaram pelas validações sintáticas acima.
