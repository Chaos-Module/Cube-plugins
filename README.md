# Cube-plugins

Cube 的预编译 `.cube` 功能包仓库。上传结构：

```text
Xiaomi Smart Band 10 Pro/
  3.101.043/
    brightness.cube
    keyboard.cube
  4.200.001/
    another-feature.cube
Xiaomi Smart Band 11/
  1.0.001/
    another-feature.cube
```

上面的新机型、固件目录仅演示目录约定，不表示这些包或设备适配已存在。
功能包规范见 [Cube 开发指南](https://github.com/Chaos-Module/Cube/blob/main/docs/DEVELOPMENT.md)。

## CI 选择范围

提交已编译的 `.cube` 即可，不需要提供源码、指定待测目录或维护固件文件夹清单。

- **push**：比较事件的 `before` 与 `after`，包含同一次推送中的所有提交。
- **创建或更新 PR**：从目标分支与 PR head 的共同祖先比较到 PR head，检查整个 PR 新增、修改的包；更新后会重新检查这些 PR 变动包。
- **新建分支的首次 push**：以 GitHub 事件列出的最早推送提交的父提交为边界，排除从原分支继承的旧包。仓库首次提交则以空树为边界。
- 重命名检查新路径；删除的包跳过。文件名中的空格和中文按完整 Git 路径处理。
- 本次没有新增、修改的 `.cube` 时，明确报告 `no changed cubes`。不回退到全仓扫描。
- 无法确定比较范围时检查失败，不以全量扫描或静默跳过代替。

CI 从指定 head 的 Git blob 读取文件，不受工作区未提交文件或 PR 合并提交影响。
回归测试只使用临时仓库和内存夹具，不遍历仓库中未变化的 `.cube`。

## 每个包的检查

1. 路径符合 `<机型>/<固件>/<文件名>.cube`；机型和固件不使用固定目录清单。
2. 原始 `manifest.cbm` 的 target 与目录一致，例如 `Xiaomi Smart Band 10 Pro/3.101.043/` 对应 `band10pro-3.101.043`。新固件目录自动沿用该规则。
3. CBM1/ABI 1 元数据、包大小、STORED ZIP 结构、本地与中央目录一致性、CRC、重复条目、资源顺序和路径。
4. 模块、图标和资源的 SHA-256；图标尺寸与透明圆外区域；存在时核对 JSON 与二进制元数据的一致性。
5. 使用 `.cube-revision` 固定的 Cube `cubectl verify-elf` 检查 ARM ELF、软浮点、符号和重定位。只解析模块，不执行上传的代码。

新固件沿用 CBM1/ABI 1 时，新增目录即可继续校验。格式或 ABI 变化时需要更新校验工具。
包内 AP SHA-256 作为声明记录；此流程不下载固件核实其真实性，也不证明设备硬件功能或真机兼容性。

每个变动包均会得到独立结果，一个包失败后继续检查其余包，最后统一返回失败。
Actions Summary 和 `cube-verification` artifact 中提供 `verification.json`、`verification.md`。
正式校验步骤通过 `--github-summary` 写入 Actions 摘要；回归测试和普通本地调用只生成报告文件。
PR 审核和合并由维护者完成。

## 本地运行

Python 3.11+ 和 Git 可运行目录、包格式与选包回归：

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m ruff check tools tests
python3 -m ruff format --check tools tests
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

完整校验还需要通过 rustup 安装 Rust 1.85.1，及固定版本的 ELF 校验器：

```sh
rustup toolchain install 1.85.1 --profile minimal
git clone https://github.com/Chaos-Module/Cube.git work/Cube
git -C work/Cube checkout "$(cat .cube-revision)"
cargo +1.85.1 build --locked --manifest-path work/Cube/Cargo.toml -p cubectl --target-dir work/cube-target
```

指定两次提交的完整 SHA，复现一次变更检查，无需指定任何机型或固件目录：

```sh
python3 tools/changes.py --base <before-sha> --head <after-sha>
python3 tools/verify.py
```

GitHub Actions 中会自动从事件获取比较范围，不需要手填 SHA。
设置 `CUBE_CONTROL=/absolute/path/to/cubectl` 可在本地回归中一并运行真实 ELF 集成测试。
