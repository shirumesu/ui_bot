# UI Bot Setup Design

## Overview
This design document details the setup of `ui_bot` at `D:\program\project\ui_bot`, a Nonebot-based Python application integrated with NapcatQQ, GsCore, aemeth_ai, and XutheringWavesUID.

## Architecture & Data Flow
- **Environment Management**: Python 3.11 with `uv` for lightning-fast resolution and isolated virtual environments.
- **Bot Framework**: Nonebot2 with Fastapi driver and OneBot V11 adapter.
- **QQ Protocol Implementation**: NapcatQQ headless version, deployed inside `adapter/qq/`. It communicates via reverse WebSocket to Nonebot2's OneBot V11 adapter port (default `8080`).
- **Plugins**:
  - `GsCore`: The core framework plugin (from https://docs.sayu-bot.com/).
  - `aemeth_ai`: Provides AI integration.
  - `XutheringWavesUID`: Provides functionality for Wuthering Waves.

## Project Structure
- `D:\program\project\ui_bot`
  - `.venv/`: Python 3.11 virtual environment managed by `uv`.
  - `bot.py`: Entry point for Nonebot.
  - `.env` / `.env.prod`: Nonebot configurations (host, port, plugin paths).
  - `pyproject.toml`: Project metadata and dependencies (nonebot2, nonebot-adapter-onebot11, fastapi, uvicorn, etc).
  - `adapter/qq/`: Contains NapcatQQ binaries and configurations (like `napcat.bat` and `ob11.json` or `config.json`).
  - `src/plugins/`: Contains git submodules or cloned directories for `aemeth_ai` and `XutheringWavesUID`, or they are installed as `uv` dependencies if available via PyPI.

## Execution Steps
1. Initialize the Python environment with `uv` and install core dependencies.
2. Scaffold standard Nonebot project files (`bot.py`, `pyproject.toml`).
3. Setup `adapter/qq/` by downloading the NapcatQQ headless binary and generating OneBot V11 configurations.
4. Install `GsCore` (via PyPI or Git).
5. Install `aemeth_ai` and `XutheringWavesUID` into `src/plugins/` and satisfy their dependencies.
6. Test and verify connection logs between NapcatQQ and Nonebot.
