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
