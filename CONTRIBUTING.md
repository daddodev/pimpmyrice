# Contributing to PimpMyRice

Thanks for contributing! All documentation lives at [pimpmyrice.vercel.app/docs](https://pimpmyrice.vercel.app/docs).

- [💬 Discord](https://discord.gg/TDrSB2wk6c)
- [🐛 Issues](https://github.com/daddodev/pimpmyrice/issues)

## Quick Start

```bash
git clone https://github.com/YOUR_USERNAME/pimpmyrice.git
cd pimpmyrice
uv sync --dev
uv pip install -e .
uv run pytest
```

## Code Standards

All checks run in CI. Set them up in your editor or run them locally before pushing:

```bash
uv run ruff check src/pimpmyrice tests
uv run ruff format --check src/pimpmyrice tests
uv run isort --check src/pimpmyrice tests
uv run mypy src/pimpmyrice tests
uv run pytest
```

Fix automatically where possible:

```bash
uv run ruff check --fix src/pimpmyrice tests
uv run ruff format src/pimpmyrice tests
uv run isort src/pimpmyrice tests
```

### Style

- **Line length**: 88 characters
- **Type hints**: Strict mode enabled
- **Imports**: stdlib → third-party → local (use `TYPE_CHECKING` for circular deps)
- **Docstrings**: Google-style
- Use `pathlib.Path` and Pydantic models, and raise `Exception` with a short lowercase message for errors

## Pull Requests

1. Create a focused branch: `git checkout -b feature/description`
2. Make atomic commits following existing patterns
3. Ensure all checks pass
4. Reference related issues in the PR description

## License

Contributions are licensed under MIT.
