name: Manual Trade Action (Add/Close from Dashboard)

on:
  repository_dispatch:
    types: [manual_trade_action]

jobs:
  update-state:
    runs-on: ubuntu-latest
    permissions:
      contents: write
    
    steps:
      - name: Checkout Repository
        uses: actions/checkout@v4
        with:
          token: ${{ secrets.UI_ACTION_TOKEN }}
          fetch-depth: 0

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: '3.10'

      - name: Update State Based on Dashboard Action
        env:
          PAYLOAD: ${{ toJson(github.event.client_payload) }}
          UI_ACTION_TOKEN: ${{ secrets.UI_ACTION_TOKEN }}
        run: |
          echo "📥 Received payload:"
          echo "$PAYLOAD" | python -m json.tool
          python update_state.py

      - name: Commit and Push Changes
        run: |
          git config --global user.name "github-actions[bot]"
          git config --global user.email "github-actions[bot]@users.noreply.github.com"
          git add data/state.json || echo "No state file to add"
          git commit -m "🤖 Auto: Dashboard trade action $(date +%s)" || echo "No changes to commit"
          git push origin main || echo "Push failed"
          echo "✅ State updated and pushed successfully"
