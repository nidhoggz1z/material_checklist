# 独立材料清单服务离线部署（MinerU 生产版）

## 1. MinerU 单包部署（Docker 默认方式）

在 Linux `amd64` 目标机解包后执行。首次部署只需填写正式目录下的 `checklist.env`：

```bash
tar -xf huanban.tar
bash release.sh
cd /data/deploy_material-checklist
vi checklist.env
bash start.sh
curl --noproxy '*' -i http://127.0.0.1:18008/ready
bash show.sh
```

配置模板见 [deploy/config.mineru.env.example](deploy/config.mineru.env.example)，按 8 类共 12 项填写：
- **文本大模型**：`CHECKLIST_MODEL_URL`（支持根地址、`/v1` 或完整 `/v1/chat/completions`）、`CHECKLIST_MODEL_NAME`、`CHECKLIST_MODEL_API_KEY`（原始值，不加 `Bearer`）。
- **影像服务**：`CHECKLIST_IMAGE_URL`（含协议，作为相对路径地址头及完整签名 URL 允许同源前缀）、`CHECKLIST_IMAGE_AU`（原始值，免鉴权时留空；相对路径自动拼接 `?au=...`，完整签名 URL 原样请求）。
- **MinerU OCR**：`CHECKLIST_MINERU_URL`（支持根路径、`/v1` 或完整 `/v1/chat/completions`，无协议默认按 `http://`，服务自动补全 `/v1/chat/completions`）、`CHECKLIST_MINERU_MODEL`（默认 `model`）、`CHECKLIST_MINERU_API_KEY`（免鉴权留空）、`CHECKLIST_MINERU_TIMEOUT`（默认 `30`）、`CHECKLIST_MINERU_MAX_CONCURRENCY`（默认 `4`）。
- **CP 回调与并发**：`CHECKLIST_CP_URL`（含协议，默认带五个固定 CP 请求头）、`CHECKLIST_TASK_CONCURRENCY`（默认 `5`）。

每行只填等号右侧原值，不套引号。正式 `checklist.env` 以只读挂载进入容器 `/etc/checklist.env`，须限制宿主机文件权限。`release.sh` 导入镜像、初始化空规则目录和缺失的配置，升级时自动保留已有 `checklist.env`、规则目录和 `runtime/` 数据。修改配置后在任务处理完毕时运行 `bash start.sh` 重建容器。日志位于 `runtime/production/logs`。

> 详细日志开启时，新受理任务的 `01_请求报文_输入.json` 按收到的请求体原样保存，导出诊断包可能含影像签名与客户信息，须限制宿主机日志目录与导出文件访问权限。

---

### 更新产品模板映射

宿主机文件为 `/data/deploy_material-checklist/rules/产品模板映射表.xlsx`。首次升级运行 `bash release.sh` 会补齐缺少的映射表和补充 GRC 清单，保留已有文件。随后在部署目录执行 `bash start.sh`。

1. 只保留一个工作表，首行依次为“产品名称”“中间态产品模板”。每行填写两个文本值，产品名称唯一。模板填 Word 清单文件名去掉“材料清单.docx”后的名称。要让某个产品走兜底，删除对应整行。
2. 保存后替换原文件。服务默认每 30 秒检查一次，新版本仅用于新受理任务，无需重启。重复产品、空缺、公式、模板不存在等错误会使整次更新失效，原有效版本继续使用。通过 `GET /health` 查看 `ruleVersion` 和 `ruleError`，校验失败时在容器日志中查找行号。
3. 详细日志 `06_产品匹配_输出.json` 中，`matchMethod` 依次可能为查表、同名 Word、模型同义匹配、通用兜底（`mapping`、`exact`、`model`、`generic`）。`grcMethod` 表示按原产品、按模板或无文件（`product`、`template`、`none`）。`word` 和 `grc` 记录实际清单。

### 日志核对与权限

- 宿主机默认目录为 `/data/deploy_material-checklist/runtime/production/logs`。启动前测试写入，启动后核对 `service.json` 和容器 `/health` 的 `instanceId`。执行 `bash show.sh` 可看实际挂载路径、镜像、实例和请求数。
- 首次启动使用启动账号的主组，sudo 启动时取调用者主组。若以 root 直接部署，可用 `LOG_GROUP="$(id -gn ocr)" bash start.sh` 将读取权限给运维账号 ocr 所在主组（按现场授权选组）。下次沿用该组。父目录必须允许该组进入。日志目录 2750，文件 640，保留配置 600 和数据目录 700。升级首次迁移旧日志权限，跳过链接。
- 用 Postman 向业务调用方实际配置的 `POST /api/v1/tasks` 发送 `application/json` 的 `[]`。应返回 422，不创建任务也不回调。核对响应头 `X-Checklist-Instance`、`/health` 中的 `instanceId` 和宿主机 `service.json`。同一进程的 `receivedSinceStart` 应增加，`YYYY-MM-DD/error.txt` 应出现 `HTTP_422`。若不一致，请核对端口、代理转发和负载均衡后端。
- `/health` 的 `tasks` 是当前数据库任务状态计数，`storageReadable` 指示查询是否成功。缺字段回调计入 `rejected`，不会出现在 `FAILED` 列表。`receivedSinceStart` 在进程重启时清零。入口错误写入按日的 `error.txt`，不保存错误请求正文。
- 受理后查看 `YYYYMMDD/任务号_时间/accepted.json`。结束后即使关闭详细日志，也会写 `00_运行总览.json` 和 `生成异常.json`。失败时查询 `GET /internal/v1/logs/{taskId}/errors`，`direct_cause` 包含模型 HTTP 状态、超时类型、截断标记或 JSON 行列，`stage` 和 `batch` 对应失败阶段和批次。

## 2. 准备内部离线交付（`huanban.tar`）

在具备 Docker BuildKit 的 Linux 或 WSL 构建机运行，需提前准备一份含 `publication.json` 的规则版本目录：

```sh
# 1. 构建兼容旧版 Docker (glibc 2.31 + Python 3.12 + SQLite 3.55.0) 的基础镜像
docker build --platform linux/amd64 --provenance=false -f deploy/Dockerfile.base \
  -t material-checklist-cpu-base:g-bullseye deploy

# 2. 下载 MinerU 版 Linux amd64 离线 wheels
python3.12 deploy/build_offline.py wheels --mineru --output dist/mineru-wheels

# 3. 准备构建上下文与规则归档
python3.12 deploy/build_offline.py stage \
  --mineru --output dist/build-mineru/context --wheelhouse dist/mineru-wheels
python3.12 deploy/build_offline.py rules \
  --source /internal/published-rules --output dist/build-mineru/rules.tar

# 4. 离线构建镜像并合成单个 huanban.tar（现场 MinerU 地址通过环境变量注入，不提交到公开源码）
VERSION=mineru-prod \
BUILD_CONTEXT=dist/build-mineru/context \
RULES_ARCHIVE=dist/build-mineru/rules.tar \
MINERU_URL="<现场OCR地址端口>/Others/mineru-vlm-inference/" \
bash huanban_tar.sh --build-arg CPU_BASE=material-checklist-cpu-base:g-bullseye
```

- 公开源码白名单由 `deploy/public_manifest.txt` 定义，另可用 `python3.12 package.py` 导出纯源码归档 `src.tar`。
- 交付产物输出在 `dist/material-checklist-<VERSION>/` 下，含 `huanban.tar`、1G 分片 `huanban.tar_*` 与 `SHA256SUMS`。验包可用 `tools/check_release.py` 的 `verify_bundle(..., mineru_url=...)`。

---

## 3. Kubernetes 单副本部署

Kubernetes 模板位于 `deploy/k8s/`（`deployment-mineru.yaml`、`service.yaml`、`ingress.yaml`），采用单副本、`Recreate` 策略、单个 Uvicorn worker 与独占 SQLite 状态卷 `checklist-state`（建议 `ReadWriteOncePod`）；`checklist-rules` 只读挂载；`checklist-credentials` 通过 initContainer 复制为内存卷普通文件（权限 `0400`）。

```sh
export CHECKLIST_NS=checklist
kubectl -n "$CHECKLIST_NS" create configmap checklist-config --from-env-file=checklist.env
kubectl -n "$CHECKLIST_NS" create secret generic checklist-credentials \
  --from-file=model.key=/secure/model.key \
  --from-file=internal.key=/secure/internal.key
kubectl -n "$CHECKLIST_NS" create secret generic checklist-callback \
  --from-file=headers.json=/secure/cp-headers.json

kubectl set image --local -f deploy/k8s/deployment-mineru.yaml \
  "checklist=$CHECKLIST_IMAGE" "stage-credentials=$CHECKLIST_IMAGE" -o yaml |
  kubectl -n "$CHECKLIST_NS" apply -f -
kubectl -n "$CHECKLIST_NS" apply -f deploy/k8s/service.yaml
kubectl -n "$CHECKLIST_NS" apply -f deploy/k8s/ingress.yaml
kubectl -n "$CHECKLIST_NS" rollout status deployment/material-checklist --timeout=180s
kubectl -n "$CHECKLIST_NS" exec -i deployment/material-checklist -- \
  python -B - --data-dir /var/lib/checklist/production/data < deploy/check_storage.py
```

---

## 4. 切换与回退

- 切换前先暂停旧服务新受理、核对在途任务及 `SENT`/`UNKNOWN` 投递，并备份一致性状态库与配置。禁止新旧服务同时回调同一笔业务。
- Docker 升级或回退可使用同目录的 `stop.sh` / `rollback.sh` / `restore.sh`，挂入的 `runtime/`、规则与 `checklist.env` 均保留在宿主机。
- 运维接口（按 `taskId` 查步骤日志、下载诊断 ZIP、在线调参与回滚）见 [deploy/运维接口.md](deploy/运维接口.md)。
