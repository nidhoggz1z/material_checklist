# 独立材料清单服务（MinerU 生产版）

本仓库仅保留当前生产已验证跑通的 **MinerU 远程 OCR 版独立材料清单服务**（无本地 PaddleOCR 权重与旧版遗留代码）。

服务接收 CP 材料清单任务，下载批复 PDF，逐页渲染图片调用内网 MinerU VLM OCR 接口识别正文，再按已发布规则版本与文本大模型生成材料清单并回调 CP。对外入口为 `POST /api/v1/tasks`，健康检查为 `GET /health` 与 `GET /ready`。

## 核心文档

- [开发交接手册](HANDOFF.md)：代码速查、日志排查、离线打包与回归验证命令
- [离线部署说明](DEPLOYMENT.md)：`huanban.tar` 单包部署、Docker 与 Kubernetes 单副本运维
- [运维接口说明](deploy/运维接口.md)：按 CP 任务编号查日志、导出诊断包、热更新与回滚
- [材料清单服务接口文档](docs/standalone/材料清单服务接口文档.md)
- [CP 报错信息汇总与排查手册](docs/standalone/CP报错信息汇总与排查手册.md)
- [业务筛选与校验规则确认清单](docs/standalone/业务筛选与校验规则确认清单.md)

## 本地运行与回归测试

使用 Python 3.12，参考 [MinerU 精简配置模板](deploy/config.mineru.env.example) 准备运行环境：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r src/requirements-mineru.txt
.venv\Scripts\python.exe -m uvicorn main:app --app-dir src --host 127.0.0.1 --port 8000 --workers 1
```

运行全量独立服务测试与 HTTP 冒烟验证（全程离线，使用模拟影像、OCR、模型与回调）：

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path -LiteralPath 'src').Path + ';' + (Resolve-Path -LiteralPath 'tests').Path
.venv\Scripts\python.exe -B -m unittest discover -s tests/standalone -t tests -p "test_*.py"
.venv\Scripts\python.exe -B smoke_check.py
```

## 离线交付打包

使用 `deploy/build_offline.py` 与 `huanban_tar.sh` 构建 Linux `amd64` 单包 `huanban.tar`（含 Docker 镜像、离线 wheelhouse、规则归档与运维脚本），详见 [DEPLOYMENT.md](DEPLOYMENT.md) 和 [HANDOFF.md](HANDOFF.md)。真实业务规则、现场凭据与客户报文不纳入本仓库。
