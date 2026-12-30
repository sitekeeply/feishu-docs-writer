# Feishu Docs Writer · 飞书文档读写

`feishu-bot-docs` 是一个 Codex 技能，也可以作为 Python 命令行工具使用。它能把 Markdown 写成飞书新版云文档，读取文档和知识库正文，提取表格与代码，并核对所有权和分享设置。

> [!IMPORTANT]
> **`create` 默认允许互联网上获得链接的人阅读和复制。** 仅供协作者访问时加 `--private`。两种模式下，新文档都由机器人持有，本地配置的管理员获得可管理权限。只想检查草稿时用 `create --dry-run`。

## 先试一份离线草稿

需要 Python 3.9 或更高版本，脚本只用标准库。有仓库读取权限时，克隆后即可试用。下面的命令不访问飞书，也不需要配置密钥。

```sh
git clone https://github.com/sitekeeply/feishu-docs-writer.git
cd feishu-docs-writer
tool="skills/feishu-bot-docs/scripts/feishu.py"
python3 -B "$tool" create --dry-run --title '版本周报' - <<'MD'
# 本周进展
- 已完成 **文档导出**
- 下周核对发布设置

| 模块 | 状态 |
| --- | --- |
| 导出 | 已完成 |
| 分享 | 待核对 |
MD
```

输出应包含「离线文稿检查通过」、1 个标题块和一组表格列宽。离线检查验证文稿能转换成文档块，实际排版和访问范围需在飞书中核对。

## 安装到 Codex

在仓库根目录运行以下命令，只复制 [技能目录](skills/feishu-bot-docs)。默认安装到 `~/.codex/skills/feishu-bot-docs`，也支持自定义 `CODEX_HOME`。已有同名目录时会停止，保留原安装。

```sh
python3 - <<'PY'
from pathlib import Path
import os
import shutil

home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
skill = Path("skills/feishu-bot-docs")
target = home / "skills" / skill.name
try:
    shutil.copytree(skill, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
except FileExistsError:
    raise SystemExit(f"已存在 {target}，未覆盖。")
print(f"已安装到 {target}")
PY
```

重新打开 Codex 会话后，可以试试下面的说法。

- 「用 `$feishu-bot-docs` 把这些笔记整理成操作手册，先看草稿，暂不发布。」
- 「总结这个飞书知识库链接，列出表格里的待办，保留原文链接。」
- 「把确认好的周报写到飞书，关闭链接分享，回读核对表格和权限。」

## 配置飞书机器人

在线命令使用 **macOS 钥匙串**。在[飞书开发者后台](https://open.feishu.cn/app)创建企业自建应用，启用机器人，按[所需权限](skills/feishu-bot-docs/SKILL.md#配置)配置应用身份并发布生效。读取已有文档还需要机器人有该文档或知识库的访问权。

在本机交互式终端执行以下命令。如果直接使用仓库中的脚本，沿用上文的 `tool` 变量即可。

```sh
tool="${CODEX_HOME:-$HOME/.codex}/skills/feishu-bot-docs/scripts/feishu.py"
python3 "$tool" setup
```

首次运行按提示输入 App ID、管理员在该应用下的 Open ID 或飞书邮箱，再按钥匙串提示输入 App Secret。`setup` 保存配置后自动检查权限。已有配置可用 `python3 "$tool" check` 复查。两者都会检查读写权限并尝试核对知识库和删除权限，不会创建或删除文档。无需为通过可选检查而开通删除权限。

`~/.config/feishu-bot-docs/account.json` 只记录应用和管理员标识，同目录下还有按文档 ID 保存的恢复记录。App Secret 存入钥匙串。请勿把这些文件、密钥或真实文稿提交到仓库。

## 常用操作

| 要做的事 | 命令 |
| --- | --- |
| 读取正文 | `python3 "$tool" read '文档链接或ID'` |
| 读取知识库中的新版文档 | `python3 "$tool" read '知识库链接' --format text` |
| 获取版本和原始文档块 | `python3 "$tool" read '文档链接或ID' --format json` |
| 检查本地 Markdown | `python3 "$tool" create --dry-run --title '周报' ./body.md` |
| 创建文档并关闭链接分享 | `python3 "$tool" create --private --title '周报' ./body.md` |
| 核对所有权、表格列宽和分享设置 | `python3 "$tool" inspect '文档链接或ID'` |
| 预览单篇删除目标 | `python3 "$tool" delete '文档链接或ID' --dry-run` |

创建中断后先查原链接和恢复记录。已有文档 ID 时，在原创建命令中追加 `--resume 文档ID`，保持正文、标题、身份和分享范围不变。授权或分享结果不明时先核对原文档，避免重复操作。

更多细节见 [技能说明](skills/feishu-bot-docs/SKILL.md)，包括 Markdown 支持范围、按块更新和单篇删除的核验流程。更新已有文档需复用 Python 接口，命令行没有 `update` 子命令。

## 离线测试

在仓库根目录运行。测试使用模拟响应和临时目录，无需飞书账号。

```sh
python3 -B -m unittest discover -s tests -v
```
