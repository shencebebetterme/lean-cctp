# Lean CCTP · 跨链到账核验

用 Lean 4 逐笔核对 CCTP V2 源端销毁、目标端铸造和业务账本。

[English](README.md) · [导入自己的记录](docs/trace.zh-CN.md) · [证明](CCTP/Settlement.lean) · [LeanFactory](https://github.com/shencebebetterme/LeanFactory) · [原生 EVM 回执](docs/rpc.zh-CN.md) · [Circle 接口存档](docs/iris.zh-CN.md)

> **两笔订单各到账 1,000,000 个最小单位，但两条分录都引用了错误的回执。**

目标端按相反次序收到两笔款项，合约分别铸造了正确的金额，也拒绝了两次重复提交。我们故意让 SQLite 按源端和目标端的行号配对。总入账仍为 2,000,000，手续费仍为 27，所有代币转移记录完全相同。

| 源端订单 | 销毁额 | 费用 | 第几笔到账 | 实际收款人 | 错误分录中的收款人 |
|---|---:|---:|---:|---|---|
| 4101 | 1,000,027 | 27 | 2 | `0x22d4…e32b` | `0xe11b…882d` |
| 4102 | 1,000,000 | 0 | 1 | `0xe11b…882d` | `0x22d4…e32b` |

[两份账本](examples/raw/)对应**同一批内存 EVM 调用**。这批数据还可以测试旧索引器迁移。两个不同的 32 字节 nonce，低 64 位都是 17。目标端应按部署实例使用完整 nonce。源端消息的 nonce 仍为零，本应用在 `hookData` 中写入唯一的 8 字节订单号，用来关联销毁和到账。

## 离线复验

在仓库根目录使用 [Lean 4.35.0](lean-toolchain) 和 Python 3.10 以上版本。回放归档记录无需安装 Node 依赖或连接区块链。

```sh
lake build
python3 -S scripts/verify.py examples/good.json
python3 -S scripts/verify.py examples/bad.json   # 预期退出码 1
```

| 记录 | 销毁额 | 入账额 | 费用 | 退出码 |
|---|---:|---:|---:|---:|
| [单笔最终确认](examples/baseline.json) | 1,000,000 | 1,000,000 | 0 | 0 |
| [按订单号配对](examples/good.json) | 2,000,027 | 2,000,000 | 27 | 0 |
| [费用达到上限，确认等级高于请求值](examples/alternate.json) | 806 | 766 | 40 | 0 |
| [按到账顺序配对](examples/bad.json) | 2,000,027 | 2,000,000 | 27 | 1 |

反例中的 `verified: true` 表示内核已复验拒绝证明。只有 `checks.posting_pairing` 失败。按 nonce 对照 `missing` 和 `unexpected` 中的两组明细，可分别定位记错的订单号。退出码 2 表示输入格式、工具或证书错误。

### 用原始 EVM 日志和账本重建反例

```sh
out=$(mktemp -d)
python3 -S scripts/from_logs.py examples/raw/good.calls.json \
  examples/raw/bad.journal.json "$out/window.json"
cmp "$out/window.json" examples/bad.json
python3 -S scripts/verify.py "$out/window.json" --write "$out/Rejected.lean"   # 退出码 1
python3 -S scripts/verify.py "$out/window.json" --verify "$out/Rejected.lean"  # 退出码 1
```

[导入说明](docs/trace.zh-CN.md)列出另一批数据所需的事件及余额读数。证书包含归一化 JSON 原始字节的 SHA-256 摘要与类型化消息。复验时先重新生成源码，逐字节比对证书，最后只把重新生成的源码交给 `lean --trust=0`。

### 保留原始证据并核对部署身份

同时替换原始记录中的 transmitter 和相应日志发出地址，可以得到完全相同的归一化批次。将余额前后读数同时平移，差额也不会变化。可选的[导入审计](scripts/audit.py)对照独立提供的部署配置，把原始输入字节和 Lean 证明一起绑定到清单。

```sh
out=$(mktemp -d)
set -- --window config/local-deployment.json examples/raw/good.calls.json examples/raw/good.journal.json
python3 -S scripts/audit.py "$@" --write "$out/batch"
python3 -S scripts/audit.py "$@" --verify "$out/batch"
```

重复传入 `--window EXPECTED CALLS JOURNAL` 可联合审计多份导出。[CCTP.Audit](CCTP/Audit.lean) 核对两个 transmitter、源端 minter、完整路由和原始余额读数。通过审计时，目标链 ID、目标 transmitter 和完整 nonce 共同确定跨批次唯一分录。[审计说明](docs/trace.zh-CN.md#绑定原始证据)介绍归档、独立摘要复核和本地 EVM 的重叠批次实验。

## Lean 证明了什么

- [Wire.roundtrip](CCTP/Wire.lean) 证明对 148 字节消息头、228 字节销毁信息和 8 字节订单号解码后重新组装，能恢复每个输入字节。中继只允许改动 nonce、实际确认等级、费用和过期区块。
- [模型](CCTP/Model.lean)检查路由、调用者、确认等级、过期高度、费用上限、接收事件中的消息体、代币变动、nonce 消耗和后续重试。通过两次排列检查，允许各表按不同次序到达。
- [CCTP.sound](CCTP/Settlement.lean) 为每次销毁推出唯一到账记录及准确分录。净额加手续费逐笔等于原始扣款，总额也守恒。拒绝证书用 `CCTP.complete` 证明 `¬ CCTP.Valid sample`。
- [Valid.mispaired](CCTP/Settlement.lean) 对**任意**至少有两行的有效账本证明，交换头两行的结算明细而保留各自订单号，总额和转账多重集都不变，归属却必然出错。[联合测试](scripts/pair.lean.in)把这个定理应用到实际 SQL 输出。

## 重新采集

```sh
./scripts/check.sh                   # 离线测试、leanchecker 和公理审计
npm ci --ignore-scripts --no-audit --no-fund
npm run fetch                        # 固定版本的合约及两个子模块
./scripts/check.sh --evm             # 完整复验并与新采集结果逐字节对照
node scripts/capture.mjs "$(mktemp -d)/capture" --raw
```

采集需要 Node 22.14 以上版本（实测 24.15.0）、Git 和[锁定的开发依赖](package-lock.json)。用 Solidity 0.7.6 编译 Circle 的 [MessageTransmitterV2](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2/MessageTransmitterV2.sol)、[TokenMessengerV2](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2/TokenMessengerV2.sol)、[TokenMinterV2](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2/TokenMinterV2.sol) 和代理合约。[两个本地 EthereumJS 实例](scripts/evm.mjs)运行这些合约。[采集器](scripts/capture.mjs)还实测了过期高度恰好等于当前高度、费用超过上限、确认等级为 499 三种合约拒绝情形。

**适用范围**。本地集成实验使用[六位小数测试代币](scripts/LocalAsset.sol)和一次性本地签发者，不涉及公共链交易和真实资金。错误由示例 SQL 注入，未据此推断 Circle 合约有缺陷。Lean 核验给定批次的会计一致性，前提包括路由配置正确、记录完整、外部证明可信、ABI 提取和状态读数可靠。链共识、交易真实性、Solidity 实现本身以及批次之外的余额仍需外部核验。

## 验证原生 JSON-RPC 导出

[RPC 适配器](docs/rpc.zh-CN.md) 接收标准区块头、选定的直接合约交易、回执和历史代币读数。它逐项检查事件主题、ABI 字节和**收款人的 Transfer 日志**。账本需要独立提供这条日志的六个定位字段。仅验证旧版金额与订单关系，无法区分两笔交易的位置被互换的情况。

```sh
lake build
out=$(mktemp -d)
d=examples/rpc-plain
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/destination.json" "$d/journal.json" --write "$out/audit"
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/destination.json" "$d/journal.json" --verify "$out/audit"
```

| 本地 Ganache 采集 | 源链直接调用 | 代币事件 | 结果 |
|---|---|---|---|
| [订单号在 hook 中](examples/rpc/) | `depositForBurnWithHook` | 6 位小数测试 ERC-20 | 通过 |
| [外部订单映射](examples/rpc-plain/) | `depositForBurn` | Circle FiatTokenV2_2 及其代理，使用测试余额 | 通过 |
| [交换两条收款日志的定位信息](examples/rpc-swapped.json) | 同一批带 hook 的交易 | 两笔实付与总额不变 | 已证明无效 |
| [替代分支](examples/rpc/rollback.json) | 相同的源链交易 | 目标链两笔铸币均消失 | 待定 |

[Valid.provenance](CCTP/RPC.lean) 为每笔销毁和对应回执提供两条链上的事件见证。[成对证明](scripts/rpc_pair.lean.in) 说明账本为什么必须保留精确的日志定位。请以联合验证结果作为本模型的最终判断。验证器不连接钱包或网络，本地复现仅使用公开测试证明。回执真实性、选定窗口的完整性、独立订单映射、可信链分支选择和共识仍需另行保证。

## 从 GET 存档生成普通销毁订单的关联表

[离线 Iris 入口](docs/iris.zh-CN.md)从商户订单追溯原始交易哈希、完整 nonce 和目标交易实际使用的消息及签名字节。验收成功后输出[现有格式的部署配置](examples/rpc-plain/deployment.json)，末次轮询未完成时暂缓出证。只交换两张[等额订单的收款人](examples/iris/orders-swapped.json)，所有桥侧和接口证据都不变，[联合证明](CCTP/Iris.lean)仍能发现错误归属。HTTP 响应根据本地 Circle 合约的实际执行结果模拟。接口存档与商户原始订单的来源需要外部保证。

[LeanFactory 项目目录](https://github.com/shencebebetterme/LeanFactory/blob/main/PROJECTS.md#lean-cctp)
