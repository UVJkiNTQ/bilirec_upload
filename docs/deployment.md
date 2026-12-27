# 服务部署与访问控制

## 地址与端口

默认监听 `127.0.0.1:2366`，不要求密码。能访问端口的本机用户可管理账号和更改投稿设置。多人共用主机时建议启用验证。

使用命令行指定监听地址和端口：

```bash
bilirec-upload --root "$HOME/recordings" --host 127.0.0.1 --port 8080
```

也可将 [web.example.toml](../deploy/web.example.toml) 复制到 `~/.config/biiliupload/web.toml`，或用 `--web-config /path/to/web.toml` 指定文件。命令行参数优先。修改后重启服务。

## HTTP Basic 验证

用户名默认为 `admin`。设置密码文件即可启用。密码为单行 UTF-8 文本，不要把密码、登录文件或二维码提交到仓库。下面的命令在终端隐藏输入，仅创建新文件。

```bash
mkdir -p "$HOME/.config/biiliupload"
python3 - <<'PY'
import getpass, os, pathlib
os.umask(0o077)
path = pathlib.Path.home() / ".config/biiliupload/web.password"
password = getpass.getpass("Web 密码: ")
if not password.strip():
    raise SystemExit("密码不能为空")
with path.open("x") as f:
    f.write(password + "\n")
PY
```

在 `~/.config/biiliupload/web.toml` 中配置：

```toml
host = "127.0.0.1"
port = 2366
username = "admin"
password_file = "web.password"
```

相对路径从配置文件所在目录解析。也可传入 `--web-user admin --web-password-file /path/to/web.password`。密码文件须为私有普通文件，可用 `chmod 600` 设置权限。

- 非回环监听地址（例如 `0.0.0.0`）必须启用密码。Basic 验证本身不加密流量，不要通过不可信网络明文传输密码。远程管理优先使用 SSH 隧道，保持服务只监听回环地址。
- 登录保护覆盖首页、静态资源、账号、扫码和投稿接口。Brec 的同机回调通过独立令牌验证，详见 [Webhook v3](webhook.md)。
- 只改变本地转发端口不必修改 Webhook。改变服务监听地址或端口后，请同步检查 Brec 的回调地址。

## systemd 用户服务

[服务模板](../deploy/biiliupload.service) 默认假设仓库在 `~/bilirec_upload`，已按 README 安装到该目录的 `.venv`，录像根目录为 `~/recordings`。按实际情况调整路径。systemd 模板用 `%h` 表示用户主目录。

```bash
mkdir -p ~/.config/systemd/user
install -m 600 deploy/biiliupload.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now biiliupload.service
systemctl --user status biiliupload.service
journalctl --user -u biiliupload.service -f
```

模板默认只预览。要真实投稿，检查现有任务及每个已启用房间，确认后在服务的 `ExecStart` 末尾加上 `--publish`，再运行 `systemctl --user daemon-reload` 与 `systemctl --user restart biiliupload`。已有覆盖配置时先用 `systemctl --user cat biiliupload` 查看生效命令。

## 数据与升级

为兼容已有部署，服务名和默认数据目录沿用 `biiliupload`。默认配置和状态如下：

| 位置 | 内容 |
| --- | --- |
| `~/.config/biiliupload/cookies.json` | 可选的 biliup 登录，可用 `--cookie` 更改 |
| `~/.config/biiliupload/web.toml` | 可选的 Web 配置 |
| `~/.local/state/biiliupload/` | 数据库、扫码账号、开播封面、Webhook 令牌，可用 `--state` 更改 |

扫码最多等待 180 秒。相同 UID 的扫码更新保存在状态目录，优先于原文件。启动时和每 30 分钟检查账号，投稿前再次核验。请勿分享状态目录、带令牌的回调地址或完整调试日志。

同一状态目录只运行一个实例。升级前检查有无上传中的任务，停服务后备份状态目录。安装普通 wheel 后，更新代码需重新执行 `python -m pip install .`。旧版 `python app.py` 入口保留原先的录像目录默认值，新入口推荐显式设置 `--root`。
