
name: Alerta Raposa - Diagnostico

on:
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: alerta-raposa-monitor
  cancel-in-progress: false

jobs:
  monitor:
    runs-on: ubuntu-latest

    steps:
      - name: Baixar codigo
        uses: actions/checkout@v4

      - name: Configurar Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.12"

      - name: Executar monitor
        run: python monitor.py

      - name: Preservar historico de produtos
        run: |
          git config user.name "Alerta Raposa"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

          git add data/seen_rewards.json

          if ! git diff --cached --quiet; then
            git commit -m "Atualiza historico de produtos"
            git push
          else
            echo "Nenhuma alteracao no historico."
          fi

      - name: Salvar diagnostico
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: diagnostico-reward
          path: diagnostico_reward.json
          if-no-files-found: ignore
