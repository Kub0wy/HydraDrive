#!/bin/zsh
set -e
SCRIPT_DIR="${0:A:h}"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/hydradrive"
cp "$SCRIPT_DIR/hydradrive.py" "$HOME/.local/share/hydradrive/hydradrive.py"
cp "$SCRIPT_DIR/server_destinations.py" "$SCRIPT_DIR/server_worker.py" "$HOME/.local/share/hydradrive/"
chmod +x "$HOME/.local/share/hydradrive/hydradrive.py"
cat > "$HOME/.local/bin/hydradrive" <<'EOF'
#!/bin/zsh
exec /usr/bin/python3 "$HOME/.local/share/hydradrive/hydradrive.py" "$@"
EOF
chmod +x "$HOME/.local/bin/hydradrive"
if [[ ":$PATH:" != *":$HOME/.local/bin:"* ]]; then
  if ! grep -Fq 'export PATH="$HOME/.local/bin:$PATH"' "$HOME/.zshrc" 2>/dev/null; then
    print '\nexport PATH="$HOME/.local/bin:$PATH"' >> "$HOME/.zshrc"
  fi
fi
print 'HydraDrive installed. Open a new Terminal tab and run: hydradrive'

