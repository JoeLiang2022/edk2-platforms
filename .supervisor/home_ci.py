# ruff: noqa
# flake8: noqa
# pylint: skip-file
"""Home123 CI 容器內的驗收執行器（寫進各 repo 的 .supervisor/home_ci.py）。

Joe 2026-12-04 同意：所有 runner 都在同一個 Linux 容器裡跑 ci.toml，
不再在 Windows 上原生執行（失敗多半是環境差異，不是程式錯）。
- 工具版本：用同目錄的 toolchain.py（總管 CI 的同一份程式）照 [tools]
  安裝，快取在 /cache（runner 的 docker volume，裝一次重複用）。
- 公司網路 TLS 檢查：runner 把主機信任的 CA 掛到 /host-ca.pem，
  這裡合併進憑證檔並設給 pip／npm／git／uv。
- 原始碼唯讀掛在 /src，複製到 /work 再跑，不弄髒 runner 的工作目錄。
- 步驟語意和總管 CI 一樣：bash -eo pipefail、dir、env；任一步失敗就停。
這個檔會被 repo 自己的 lint 掃到，所以每行都短於 80 字元。
"""
import json
import os
import shutil
import subprocess
import sys
import tomllib

SRC = os.environ.get("SUP_CI_SRC", "/src")
WORK = os.environ.get("SUP_CI_WORK", "/work")
CACHE = os.environ.get("SUP_CI_CACHE", "/cache")
HOST_CA = os.environ.get("SUP_CI_CA", "/host-ca.pem")
TMP = os.environ.get("SUP_CI_TMP", "/tmp/sup-ci")
SYSTEM_CA = "/etc/ssl/certs/ca-certificates.crt"
DEFINITION = os.path.join(".supervisor", "ci.toml")
UV_VERSION = "0.9.9"  # 和總管映像檔（Dockerfile）同一版
DEFAULT_NODE = "22"   # 總管映像檔的 Node 主版本
ENV_MARK = "home_ci 環境準備失敗"
ENV_EXIT = 3


def env_fail(message):
    # 給總管看：環境問題（網路、憑證、Docker），不是 repo 的錯
    print(f"::error::{ENV_MARK}：{message}", flush=True)
    raise SystemExit(ENV_EXIT)


def trust_host_ca(env):
    """主機的 CA 合併進容器的憑證檔，交給各工具使用。"""
    try:
        extra = open(HOST_CA, encoding="utf-8").read()
    except OSError:
        return env
    if "BEGIN CERTIFICATE" not in extra:
        return env
    os.makedirs(TMP, exist_ok=True)
    bundle = os.path.join(TMP, "ca.pem")
    base = ""
    if os.path.exists(SYSTEM_CA):
        base = open(SYSTEM_CA, encoding="utf-8").read()
    with open(bundle, "w", encoding="utf-8") as out:
        out.write(base.rstrip("\n") + "\n" + extra)
    names = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "PIP_CERT",
             "CURL_CA_BUNDLE", "GIT_SSL_CAINFO", "NODE_EXTRA_CA_CERTS")
    env = {**env, **{n: bundle for n in names}}
    env["UV_NATIVE_TLS"] = "1"
    os.environ.update({n: env[n] for n in names + ("UV_NATIVE_TLS",)})
    return env


def load():
    path = os.path.join(WORK, DEFINITION)
    try:
        with open(path, "rb") as stream:
            data = tomllib.load(stream)
    except OSError:
        env_fail(f"找不到 {DEFINITION}")
    if not data.get("steps"):
        raise SystemExit(f"{DEFINITION} 沒有任何 [[steps]]")
    return data


def toolchain():
    """同目錄的 toolchain.py（總管 CI 用的同一份）。"""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    os.environ["DATA_DIR"] = CACHE
    import toolchain as tc
    return tc


def ensure_uv(env):
    """toolchain 需要 uv；沒有就裝到快取（只裝一次）。"""
    if shutil.which("uv"):
        return
    target = os.path.join(CACHE, "uv-" + UV_VERSION)
    if not os.path.isdir(os.path.join(target, "uv")):
        cmd = [sys.executable, "-m", "pip", "install", "-q",
               "--target", target, "uv==" + UV_VERSION]
        done = subprocess.run(cmd, env=env, capture_output=True,
                              text=True)
        if done.returncode:
            tail = (done.stderr or done.stdout)[-400:]
            env_fail(f"安裝 uv {UV_VERSION} 失敗：{tail}")
    sys.path.insert(0, target)


def python_for(tc, version, env):
    info = sys.version_info
    current = f"{info.major}.{info.minor}"
    if not version or version in (current, f"{info.major}"):
        return sys.executable, current
    ensure_uv(env)  # 只有要別的 Python 版本才需要 uv
    try:
        return tc.python(version), version
    except tc.ToolError as error:
        env_fail(f"Python {version}：{error}")


def node_for(tc, version):
    try:
        return tc.node(version)
    except tc.ToolError as error:
        env_fail(f"Node {version}：{error}")


def pnpm_spec():
    """package.json 的 packageManager 寫了 pnpm 版本就用它。"""
    try:
        path = os.path.join(WORK, "package.json")
        with open(path, encoding="utf-8") as stream:
            wanted = json.load(stream).get("packageManager") or ""
    except (OSError, ValueError, AttributeError):
        wanted = ""
    if wanted.startswith("pnpm@"):
        return wanted.split("+", 1)[0]
    return "pnpm@10"


def pnpm_shim(env):
    """沒有 pnpm：放一個轉給 npx 的替身到 PATH 最前面。"""
    path = env.get("PATH")
    if shutil.which("pnpm", path=path):
        return env
    if not shutil.which("npx", path=path):
        return env
    spec = pnpm_spec()
    folder = os.path.join(TMP, "pnpm-shim")
    os.makedirs(folder, exist_ok=True)
    script = os.path.join(folder, "pnpm")
    with open(script, "w", encoding="utf-8") as out:
        out.write("#!/usr/bin/env bash\n")
        out.write(f'exec npx --yes {spec} "$@"\n')
    os.chmod(script, 0o755)
    print(f"沒有 pnpm：改用 npx {spec}", flush=True)
    return {**env, "PATH": folder + os.pathsep + path}


def copy_source():
    if os.path.abspath(SRC) == os.path.abspath(WORK):
        return
    shutil.rmtree(WORK, ignore_errors=True)
    shutil.copytree(SRC, WORK, symlinks=True)


def node_heap(total_kb):
    """Node 堆積上限（MB）：照主機記憶體算，和容器沒設上限時一樣。

    Node 看到容器上限會把預設堆積調小：2026-12-16 16GB 主機、
    容器上限 12GB，預設從 4GB 掉到 2GB，SW_Engineering_Game 的
    落地檢查就 heap out of memory。容器上限只管整體用量。
    """
    total = total_kb // 1024
    return 4096 if total >= 15 * 1024 else min(2048, total // 4)


def keep_node_heap(env, meminfo="/proc/meminfo"):
    """repo 或步驟自己設了 max-old-space-size 就照它的。"""
    options = env.get("NODE_OPTIONS", "")
    if "max-old-space-size" in options.replace("_", "-"):
        return env
    try:
        with open(meminfo, encoding="utf-8") as stream:
            total = int(stream.readline().split()[1])
    except (OSError, ValueError, IndexError):
        return env
    flag = f"--max-old-space-size={node_heap(total)}"
    print(f"Node 堆積上限：{flag}", flush=True)
    return {**env, "NODE_OPTIONS": f"{options} {flag}".strip()}


def prepare(data):
    """回傳執行步驟用的環境變數（和總管 CI 的隔離方式一樣）。"""
    env = trust_host_ca(dict(os.environ))
    tc = toolchain()
    tools = data.get("tools") or {}
    exe, version = python_for(tc, str(tools.get("python") or ""), env)
    node = str(tools.get("node") or "")
    has_pkg = os.path.exists(os.path.join(WORK, "package.json"))
    if not node and has_pkg:
        node = DEFAULT_NODE
    home = os.path.join(TMP, "home")
    os.makedirs(home, exist_ok=True)
    gitconfig = os.path.join(home, ".gitconfig")
    open(gitconfig, "a").close()
    venv = os.path.join(TMP, "venv")
    made = subprocess.run([exe, "-m", "venv", venv],
                          capture_output=True, text=True)
    if made.returncode:
        env_fail("建立 Python venv 失敗：" + made.stderr[-300:])
    path = os.path.join(venv, "bin")
    if node:
        path += os.pathsep + node_for(tc, node)
    path += os.pathsep + env.get("PATH", os.defpath)
    env.update(HOME=home, CI="1", VIRTUAL_ENV=venv, PATH=path,
               GIT_CONFIG_GLOBAL=gitconfig,
               PIP_CACHE_DIR=os.path.join(CACHE, "pip"),
               NPM_CONFIG_CACHE=os.path.join(CACHE, "npm"),
               PIP_DISABLE_PIP_VERSION_CHECK="1")
    env = {**env, **strings(data.get("env"))}
    print(f"Python {version}；Node {node or '（不需要）'}", flush=True)
    if node:
        env = keep_node_heap(env)
    return pnpm_shim(env)


def strings(table):
    return {k: str(v) for k, v in (table or {}).items()}


def changed_files():
    """PR 事件：checkout 的是合併提交，第一個 parent 是目標分支。"""
    done = subprocess.run(
        ["git", "-c", "safe.directory=*", "diff", "--name-only",
         "HEAD^1", "HEAD"], cwd=WORK, capture_output=True, text=True)
    if done.returncode:
        print("看不到變更清單：" + done.stderr[-200:], flush=True)
        return None
    return done.stdout.splitlines()


def scope():
    """這次要跑哪些步驟（ci_scope）；None＝全部。
    總管派的（合併佇列）帶 SUP_CI_SCOPE；PR 事件自己用 ci-scope.toml
    和 git diff 判斷；main 驗收和其他情況全部都跑。"""
    try:
        import ci_scope
    except ImportError:
        return None
    try:
        chosen = ci_scope.decode(os.environ.get("SUP_CI_SCOPE"))
        if chosen or os.environ.get("SUP_CI_EVENT") != "pull_request":
            return chosen
        path = os.path.join(WORK, ci_scope.SCOPE_PATH)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as fh:
            rules = ci_scope.parse(fh.read())
        return ci_scope.select(rules, changed_files())
    except ValueError as error:
        print(f"驗收範圍判斷失敗，全部都跑：{error}", flush=True)
        return None


def run_steps(data, env):
    chosen = scope()
    steps, skipped = data["steps"], []
    if chosen is not None:
        import ci_scope
        steps, skipped = ci_scope.plan(steps, chosen)
        print(f"驗收範圍：{chosen.get('reason') or '全部'}", flush=True)
        if skipped:
            print("這次略過：" + "、".join(skipped), flush=True)
        if chosen["e2e"] != ci_scope.ALL and chosen["steps"] != "all":
            env = {**env, "SUP_E2E_ONLY": ",".join(chosen["e2e"])}
            print("瀏覽器測試只跑：" + (env["SUP_E2E_ONLY"] or "（無）"),
                  flush=True)
        if not steps:
            print("這次變更不需要跑驗收步驟", flush=True)
    for index, step in enumerate(steps, 1):
        name = step.get("name") or f"step {index}"
        step_env = {**env, **strings(step.get("env"))}
        cwd = WORK
        if step.get("dir"):
            cwd = os.path.join(WORK, step["dir"])
        print(f"::group::{name}", flush=True)
        script = step.get("run") or ""
        command = ["bash", "-eo", "pipefail", "-c", script]
        code = subprocess.call(command, cwd=cwd, env=step_env)
        print("::endgroup::", flush=True)
        if code:
            print(f"::error::驗收步驟「{name}」失敗（exit {code}）",
                  flush=True)
            return code
    print("全部驗收步驟通過", flush=True)
    return 0


REMOTE_TAIL = 30000  # 每個指令回傳的輸出上限（字元）；總管只看結尾


def run_remote(env):
    """總管派來的指令（sup-remote.yml）：總管的容器記憶體小，建置／瀏覽器測試改在 runner 上跑。
    先跑 SUP_REMOTE_SETUP（安裝相依套件），再依序跑 SUP_REMOTE_COMMANDS（JSON 陣列），每個指令的結果用標記
    印進 log，總管讀 job log 解析。指令失敗是結果、不是環境問題：一律 exit 0；只有環境準備失敗才非 0。"""
    commands = json.loads(os.environ.get("SUP_REMOTE_COMMANDS") or "[]")
    setup = os.environ.get("SUP_REMOTE_SETUP") or ""
    jobs = [("setup", setup)] if setup else []
    jobs += [(str(i), c) for i, c in enumerate(commands)]
    for key, script in jobs:
        print(f"::sup-remote::begin {key}", flush=True)
        done = subprocess.run(["bash", "-o", "pipefail", "-c", script],
                              cwd=WORK, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT)
        text = done.stdout.decode("utf-8", "replace")[-REMOTE_TAIL:]
        for line in text.splitlines():
            print("| " + line, flush=True)
        print(f"::sup-remote::end {key} {done.returncode}", flush=True)
        if key == "setup" and done.returncode:
            break  # 安裝失敗：後面的指令跑了也沒意義，總管會把安裝的錯誤交給工作 AI
    return 0


def main():
    copy_source()
    data = load()
    env = prepare(data)
    if "--remote" in sys.argv[1:]:
        return run_remote(env)
    return run_steps(data, env)


if __name__ == "__main__":
    sys.exit(main())
