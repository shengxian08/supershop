# 锁定依赖与构建验收

应用依赖的兼容范围仍写在 `pyproject.toml`，实际安装版本由 `uv.lock` 固定。该锁覆盖 Python3.12–3.14、平台条件以及 runtime/server、dev、build、tooling；`requirements/` 的四个 pip 文件和一个 PEP751 文件均由同一锁导出。前端继续使用 `package-lock.json` 与 `npm ci`。

锁文件固定解析结果；安装时的 `--require-hashes` 校验下载归档，`--only-binary=:all:` 拒绝隐式源码依赖构建。项目自己的构建使用已锁定的 setuptools，禁用依赖解析、索引访问和构建隔离。开发模式只把本地项目设为 editable，运行镜像安装普通 wheel。机制依据见 [uv 锁定与导出](https://docs.astral.sh/uv/concepts/projects/sync/) 和 [pip 哈希安装](https://pip.pypa.io/en/stable/topics/secure-installs/)。

## 新环境安装

在仓库根目录选择一个尚不存在的虚拟环境目录。不要把此命令当作修复已被篡改环境的工具：pip 会保留已满足版本条件的包，归档哈希不验证已有 site-packages 的磁盘内容。需要重新验收时创建新环境。

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe scripts/dependency_lock.py install --profile dev
& .\.venv\Scripts\python.exe -m pytest -q
```

`dev` 安装应用、服务器、开发依赖及锁定构建后端；`runtime` 安装运行依赖和普通本地 wheel；`tooling` 只安装锁管理/审计工具。安装脚本固定公共 PyPI 索引并忽略 pip/uv 配置变量，不读取应用 `.env` 或业务凭据。网络或哈希失败直接退出，不降低校验要求。

## 检查与明确更新

维护工具使用独立环境，避免把审计依赖混入运行镜像：

```powershell
python -m venv .tools/dependencies
& .\.tools\dependencies\Scripts\python.exe scripts/dependency_lock.py install --profile tooling
& .\.tools\dependencies\Scripts\python.exe scripts/dependency_lock.py check --uv .tools/dependencies/Scripts/uv.exe
& .\.tools\dependencies\Scripts\python.exe scripts/audit_dependencies.py --output python-audit.json
```

检查使用固定版本 uv、`--locked --offline`，核对 pyproject 与锁及五个导出文件，不自动修复工作区。显式更新流程如下，示例选择单个包；更新前应阅读对应发行说明和兼容要求。

```powershell
& .\.tools\dependencies\Scripts\uv.exe lock --default-index https://pypi.org/simple --upgrade-package fastapi
& .\.tools\dependencies\Scripts\python.exe scripts/dependency_lock.py export --uv .tools/dependencies/Scripts/uv.exe
& .\.tools\dependencies\Scripts\python.exe scripts/dependency_lock.py check --uv .tools/dependencies/Scripts/uv.exe
& .\.tools\dependencies\Scripts\python.exe scripts/audit_dependencies.py --output python-audit.json
```

更新后审查 `uv.lock`、全部导出和实际版本变化，在新环境运行受影响测试与镜像验收。`uv` 和 setuptools 在 dependency-groups 中使用明确版本，升级它们需要编辑对应固定版本。若升级 uv：先由旧 uv 重新解析锁，并单独导出 tooling 文件，按新哈希安装新 uv 后，再用新版本执行全量导出/check，保留版本迁移的审查证据。禁止只改 requirements 某一行或移除哈希来使构建通过。

## 跨平台漏洞扫描

`requirements/pylock.toml` 使用全部 extras/groups 导出，保留完整跨平台包清单。`scripts/audit_dependencies.py` 使用 pip-audit 的 PEP751 锁读取器，并在扫描前后分别核对：

- 清单的每个包名/版本与 uv.lock 中全部公共 PyPI 记录一一对应，仅排除本地项目。
- 报告覆盖全部包名/版本，没有跳过记录、缺失字段或非空漏洞列表。

不能仅在 Linux 对 pip requirements 扫描后宣称覆盖整个锁：平台 marker 会静默省略 Windows 包。该缺口已被独立审查发现并修复，实际包数量由脚本根据当次锁定清单计算，并与完整报告逐项核对。漏洞服务不可达、清单不完整或发现漏洞时，CI 失败并保留可用报告；不自动忽略漏洞、不在扫描过程中升级依赖。

前端运行 `npm audit --json`，包括开发依赖。两个扫描只提交公开依赖名称/版本，不处理业务数据。零已知漏洞不代表不存在未知漏洞、错误授权或业务逻辑缺陷；扫描结果对应当次依赖和漏洞数据库。

## 在 Linux 测试容器内验证 PostgreSQL

当 pytest 运行在挂载 Docker socket 的 Linux 测试容器中，且该容器与 Testcontainers 创建的 PostgreSQL 位于同一 Docker bridge 网络时，使用 Testcontainers 的官方直连模式：

```sh
TESTCONTAINERS_CONNECTION_MODE=bridge_ip python -m pytest -q -m integration
```

该模式使用兄弟 PostgreSQL 容器的 bridge 地址和内部端口 5432。在本项目的 Docker Desktop 验证环境中，经 `host.docker.internal` 返回宿主发布端口的路径曾在执行 SQL 之前出现 TCP 建链超时，进而产生启动恢复检查失败或存储请求 503。验证报告应记录所用连接模式，并保留驱动异常类型、SQLSTATE 和固定阶段信息。

普通 Windows 或 Linux 宿主直接运行 pytest 时，继续使用 Testcontainers 的默认宿主端口检测，不设置上述容器直连模式。应用的生产数据库地址、恢复隔离检查和超时预算由应用配置控制。

## 镜像、CI 与剩余范围

Dockerfile、Compose 与有关测试启动器的基础镜像使用经本地 registry digest 核对的引用；CI actions 使用从官方仓库标签读取并固定的 commit SHA。采用 digest 可以避免同一标签指向新内容，参见 [Docker 官方构建建议](https://docs.docker.com/build/building/best-practices/)。更新这些引用后须重新验收实际镜像。

CI 的 Python3.12/3.13/3.14 质量矩阵、PostgreSQL 和浏览器工作流均改用哈希锁安装，新增锁漂移和完整跨平台 advisory gate，上传 JSON 报告。工作流已在本地用 actionlint 检查，远端 GitHub Actions 尚未执行。构建上下文仅加入 runtime/build 导出，不包含本地工具环境或应用密钥。

当前尚未固定 Debian 软件源快照、宿主 CI runner、所有工具补丁版本和全部 OS 包；这不是字节级可复现构建的完成声明，也不是 OS 漏洞扫描验收。运维镜像仍有 `apt-get` 安装，须保留实际镜像 digest，并继续完成 OS 包锁定/扫描和安全更新策略。真实渠道、生产部署和整体安全验收仍按[完整产品清单](COMMERCE_PRODUCT_GOAL.md)推进。当前本地证据见 [Phase30 验证](reviews/phase30/verification.md)。
