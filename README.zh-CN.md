> **维护地址已变更。** [查看新版源码和文档](https://github.com/duyuuu2159/opensource-lab/blob/main/kits/cachelift/README.zh-CN.md) · 本仓库保留原有版本与提交记录。

# CacheLift

**把开发缓存从快满的 Windows 磁盘迁走：不猜目录、不直接删除、复制后校验。**

CacheLift 是一个本地优先的 Python CLI：向 npm、pip、uv 查询它们报告的缓存目录；预览迁移到另一块固定磁盘的空间需求；复制并逐文件 SHA-256 校验；最后在原位置建立 Windows 目录联接。每次迁移会写入本地事务日志，并保留原目录作为回滚备份，直到用户显式确认清理。

> Alpha 版，优先支持 Windows，无第三方 Python 运行依赖。请先阅读安全说明，并用一次性测试目录验证流程，不要直接拿重要缓存试用。

## 快速开始

需要 Python 3.12+，建议安装到隔离环境：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install .
```

### 先用中文做只读检查

把 `--lang zh-CN` 放在子命令前，可查看中文帮助、常见安全提示和只读摘要。先用 `scan` 查看各工具实际报告的缓存目录，再把下面示例中的源目录替换成你看到的路径。

```powershell
.\.venv\Scripts\cachelift.exe --lang zh-CN --help
.\.venv\Scripts\cachelift.exe --lang zh-CN scan
.\.venv\Scripts\cachelift.exe --lang zh-CN status
```

预览一个指定缓存（目标根目录需已存在，且位于另一块固定本地磁盘）：

```powershell
.\.venv\Scripts\cachelift.exe --lang zh-CN plan "$env:LOCALAPPDATA\npm-cache" --to D:\CacheLift
```

预览会列出源目录、目标路径示例、文件数量、含预留的所需空间和可用空间。退出码 `0` 表示空间充足，`1` 表示空间不足并显示缺口，`2` 表示参数或安全检查错误。`plan` 不会迁移文件。

脚本调用 `scan`、`plan` 或 `status` 时请加 `--json`，两种语言返回相同结构；其他事务命令成功时仍输出原始 JSON。省略语言参数则延续原来的英文行为。第三方工具的原始诊断可能保留英文。

### 确认迁移与回滚

先关闭可能写入该缓存的安装、构建任务，再显式执行。以下命令中的 `$id` 请填写 `move` 返回的完整事务 ID：

```powershell
.\.venv\Scripts\cachelift.exe --lang zh-CN move "$env:LOCALAPPDATA\npm-cache" --to D:\CacheLift --yes
$id = Read-Host '请输入上一步返回的事务 ID'
.\.venv\Scripts\cachelift.exe --lang zh-CN verify $id
```

`move` 会先复制到目标盘唯一暂存目录，将每个文件的 SHA-256 与源快照比对，再复读目标文件校验；确认复制过程中源元数据未变化后，把暂存目录原子改名为正式目标；原目录在原磁盘保留为备份；最后在旧路径创建并验证目录联接。

确认包管理器通过联接正常工作后，可显式删除旧备份释放原磁盘空间：

```powershell
.\.venv\Scripts\cachelift.exe --lang zh-CN finalize $id --yes
```

这是不可逆删除。Finalize 前可立即从原备份恢复，同时保留迁移后的副本：

```powershell
.\.venv\Scripts\cachelift.exe --lang zh-CN rollback $id --yes
```

Finalize 后回滚需要把目标目录复制回去，因此源盘必须有足够空间。CacheLift 不会自动删除迁移后的副本。

## 命令

| 命令 | 行为 |
| --- | --- |
| `scan` | 查询 npm、当前 Python 的 pip、uv 缓存目录并估算大小；只读。 |
| `plan SOURCE --to DEST_ROOT` | 校验路径、估算空间；不改动任何文件。 |
| `move SOURCE --to DEST_ROOT --yes` | 显式复制、校验、保留备份并创建目录联接。 |
| `verify ID` | 检查原路径联接是否准确指向日志记录的目标。 |
| `status` | 列出本地事务日志。 |
| `rollback ID --yes` | 恢复原备份；迁移后的副本保留。 |
| `finalize ID --yes` | 校验联接后删除原备份。 |
| `recover ID` | 仅在状态明确时恢复/协调中断事务；遇到歧义则不改文件。 |

事务命令可通过 `--state-dir PATH` 指定独立日志目录；默认日志位于 `%LOCALAPPDATA%\CacheLift\transactions`。

## 安全边界

- `scan`、`plan`、`verify`、`status` 不会主动修改缓存内容。`scan` 只调用包管理器 CLI 查询缓存配置目录。
- `move`、`rollback` 都要求 `--yes`；`finalize` 也需单独确认，因为它会删除原始备份。
- `scan` 不猜 npm/pip/uv 的内部目录；它们未安装或报告路径无效时会明确显示不可用。`move` 接受显式路径，便于先审阅再操作。
- 拒绝 UNC/网络盘、可移动盘、同盘或重叠路径、路径链上的重解析点、缓存内部链接/重解析点、非普通文件以及空间不足。
- 修改前对源文件做 SHA-256 快照；复制流与快照逐个比对；目标内容复读校验；原路径改名之前再次确认源元数据没有变化。
- 原目录只会在原盘改名保留，不会被自动删除。目标在目标盘同卷改名后才建立联接。每阶段都会更新原子替换的 JSON 日志。
- CacheLift 不会杀进程。请关闭可能写入该缓存的 npm/pip/uv 任务；并发写入仍有可能发生，检测到变化会在替换源路径前失败退出。
- 只有在确认包管理器经联接可正常使用后，才应执行 `finalize`。

## 范围与限制

- Alpha 版只在 Windows 上执行迁移，要求固定本地磁盘支持目录联接；不依赖 Windows 符号链接权限。
- 自动发现 npm、当前 Python 解释器的 pip、以及已安装的 uv。其他 Python 环境或自定义缓存可显式传入 `plan`/`move`。
- 联接改变的是路径映射，不改包管理器配置；缓存仍可从原配置路径访问。
- 日志用于本地恢复，不等于备份。不要用本工具迁移系统目录或活动数据库。
- 缓存只当作数据处理，不执行、不上传；没有遥测或网络客户端。

## 开发

```powershell
.\.venv\Scripts\python -m unittest discover -s tests -v
.\.venv\Scripts\python -m cachelift --help
```

测试使用一次性目录，不会迁移用户真实缓存。Windows 事务测试会自动选择与系统临时目录不同的可写固定本地磁盘；找不到时只跳过该集成测试类。若卷根目录不可写，可将 `CACHELIFT_TEST_DEST_ROOT` 指向另一块固定盘上已存在的专用测试目录。

## 开源

项目采用 MIT 许可。[英文说明](README.md) · [参与贡献](CONTRIBUTING.md)
