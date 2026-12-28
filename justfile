[windows]
set shell := ["powershell.exe", "-Command"]

# Install all dependencies
install:
    uv sync --all-groups

# Run tests
test *FLAGS:
    uv run --group test pytest {{FLAGS}}

# Run tests with coverage
test-cov *FLAGS:
    uv run --group test pytest --nbmake --cov=src --cov=tests --cov-report=xml -n auto {{FLAGS}}

# Run type checking
typing:
    uv run --group typing --group test --isolated ty check

# Run linting
lint:
    uvx prek run -a

# Run static analysis for GitHub Actions
zizmor:
    uvx --from zizmor zizmor .

# Run all checks (format, lint, typing, test)
check: lint typing test

# Regenerate tutorial recordings on Linux or macOS with a pseudo-terminal.
terminal-recordings parallel="pytask-parallel":
    uv run --isolated --no-project --with . --with pexpect --with pyte==0.8.2 --with "pandas>=3" --with matplotlib --with pillow --with "{{parallel}}" python scripts/generate_terminal_recordings.py

# Build documentation
docs *FLAGS:
    uv run python scripts/generate_cli_reference.py
    uv run --group plugin-list python scripts/update_plugin_list.py
    uv run --group docs zensical build --strict {{FLAGS}}

# Serve documentation with auto-reload
docs-serve *FLAGS:
    uv run python scripts/generate_cli_reference.py
    uv run --group plugin-list python scripts/update_plugin_list.py
    uv run --group docs zensical serve -a 127.0.0.1:8000 {{FLAGS}}

# Run tests with lowest dependency resolution (like CI)
test-lowest:
    uv run --python 3.11 --group test --resolution lowest-direct pytest --nbmake -n auto

# Run tests with highest dependency resolution (like CI)
test-highest:
    uv run --python 3.14 --group test --resolution highest pytest --nbmake -n auto
