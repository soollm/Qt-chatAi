# Dependency versions

Validated on 2026-08-24 with `D:\apy\python.exe` (Python 3.11.2). The versions below
are the direct dependencies resolved by pip during the editable installation.

| Dependency | Installed | Package `Requires-Python` |
| --- | ---: | --- |
| `langgraph` | 1.2.11 | `>=3.10` |
| `langgraph-checkpoint-sqlite` | 3.1.1 | `>=3.10` |
| `aiosqlite` | 0.22.1 | `>=3.9` |
| `langchain` | 1.3.16 | `>=3.10.0,<4.0.0` |
| `langchain-openai` | 1.6.0 | `>=3.10.0,<4.0.0` |
| `pydantic-settings` | 2.15.0 | `>=3.10` |
| `httpx` | 0.28.1 | `>=3.8` |
| `ddgs` | 9.15.0 | `>=3.10` |
| `selectolax` | 0.4.11 | `>=3.9,<3.15` |
| `browser-cookie3` | 0.20.1 | Not declared by the package |
| `chardet` | 5.2.0 | `>=3.7` |
| `pytest` | 9.1.1 | `>=3.10` |
| `pytest-asyncio` | 1.4.0 | `>=3.10` |
| `respx` | 0.23.1 | `>=3.8` |
| `ruff` | 0.16.4 | `>=3.7` |

`browser-cookie3` 0.20.1 installed from its universal Python 3 wheel and imported
successfully on Python 3.11.2/Windows. It is included only for reading cookies for a
specific target domain into memory. DeerEverywhere must not export cookies as plaintext,
log them, persist them, or send them to the model.

Installation and validation commands:

```powershell
D:\apy\python.exe -m pip install -e .
D:\apy\python.exe -m pip install -e ".[dev]"
D:\apy\python.exe -m pip check
D:\apy\python.exe -c "import langgraph, langchain, httpx"
```
