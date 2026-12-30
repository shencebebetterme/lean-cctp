# 导入 CCTP V2 结算批次

[English](trace.md) · [快速开始](../README.zh-CN.md) · [归一化记录](../examples/good.json) · [原始日志](../examples/raw/good.calls.json)

选择**一对源端和目标端部署**，在批次结算完成后核验。每笔销毁都应对应一笔成功到账和一条分录。在途转账应单独跟踪。批次尚未结清时，缺少回执本身不足以判定资金丢失。

本项目限定 EVM 地址、1∶1 代币计量、独立费用账户，并约定应用调用 `depositForBurnWithHook` 时在 8 字节钩子中写入非零且唯一的大端 uint64 订单号。消息头和消息体的版本都是 1。请求及实际确认等级只接受 1000 和 2000，且实际值不低于请求值。这些限制来自当前应用。其他钩子和确认策略需另行建模。

## 两种导入方式

1. 已有下表所列字段时，直接保存归一化 JSON。运行 `lake build` 后执行 `python3 -S scripts/verify.py window.json`。
2. 已有事件日志时，分别导出[合约调用](../examples/raw/good.calls.json)和 [SQL 分录](../examples/raw/good.journal.json)，金额始终使用整数最小单位。只用 Python 标准库即可独立重建采集时 ethers 解码得到的记录。

```sh
out=$(mktemp -d)
python3 -S scripts/from_logs.py examples/raw/good.calls.json \
  examples/raw/good.journal.json "$out/window.json"
cmp "$out/window.json" examples/good.json
python3 -S scripts/verify.py "$out/window.json" --write "$out/Proof.lean"
python3 -S scripts/verify.py "$out/window.json" --verify "$out/Proof.lean"
```

### 导出原始调用

- 从可信配置取得应用路由、源端 minter 和两个 transmitter 地址。区分 CCTP 域编号与 EVM 链编号。
- 按实际调用次序导出选中日志的 `address`、`topics` 和 `data`。每组只包含一次跨链操作，保留全部相关代币转账。导入器检查发出事件的合约、主题、零填充、动态字段偏移和长度。较大的回执需先通过执行记录划分调用范围。
- 源端日志依次包含转入 minter 的 ERC-20 转账、可选的授权事件、转入零地址的销毁、`MessageSent` 和 `DepositForBurn`。记录付款人地址，以及调用前后的付款人余额和代币总量。
- 目标端保留传给 `receiveMessage` 的实际 `message` 参数、调用人、受益人和目标端 `block.number`。日志依次包含铸造给收款人及费用账户的转账（零费用时省略后者）、`MintAndWithdraw` 和 `MessageReceived`。分别读取本次调用前后的收款余额、费用余额、总量和 `usedNonces`。按区块求差时可能混入其他转账。
- 成功到账之后如有重试，保留相同消息字节、相同类型的余额及 nonce 读数、空日志和 `Nonce already used` 的 ABI 回滚数据。没有重试时保留空数组。原始导入器仅支持此种重试。
- 独立导出账本 JSON 数组，保留应用分配的订单号，避免在导出时重新关联或修正。可以用同一批合约调用分别核对 SQL 视图的两个版本。

导入器遇到不支持的事件或编码会报错，不会访问网络。请另行保存原始证据。证明以归一化记录为输入，假定采集和提取可信。

## 绑定原始证据

原有的 `from_logs.py` 和 `verify.py` 路径核验归一化批次，证书省略了两端 transmitter、源端 minter、原始 ABI 编码和余额绝对值。可用 [`audit.py`](../scripts/audit.py) 复核完整输入。它会在本地构建 Lean 模块，生成和复验时都需要三份原始文件。

1. 从独立可信的配置取得预期部署。字段须与[示例](../config/local-deployment.json)一致，包括整数 `version` 1、完整 `route`，以及非零的 20 字节地址 `sourceTransmitter`、`destinationTransmitter` 和 `sourceMinter`。不要从待审计的日志反推预期配置。本地 EVM 示例[根据预设部署者和部署顺序计算 CREATE 地址](../scripts/local_deployment.mjs)，不读取日志。
2. 归档配置、原始调用、独立账本的完整字节，以及生成的证据目录和输出的 `manifestSha256`。把摘要单独保存在可信位置，可以检测有人同时替换整套输入与证据的情况。
3. 在相同代码版本和工具链下，以同样的顺序提供原始文件。路径可以变化。若有独立保存的摘要，用 `--expect-sha256` 指定。

```sh
out=$(mktemp -d)
set -- --window config/local-deployment.json examples/raw/good.calls.json examples/raw/good.journal.json
python3 -S scripts/audit.py "$@" --write "$out/batch" > "$out/report.json"
pin=$(python3 -S -c 'import json,sys; print(json.load(sys.stdin)["manifestSha256"])' < "$out/report.json")
python3 -S scripts/audit.py "$@" --verify "$out/batch" --expect-sha256 "$pin"
cmp "$out/batch/window-1.json" examples/good.json
```

新目录包含按输入顺序生成的 `window-1.json` 至 `window-N.json`、`Batch.lean` 和 `manifest.json`。清单记录各原始输入、归一化文件和证明的字节数与 SHA-256，也保留预期部署和本地代码版本。`code.revisionSha256` 对源码文件摘要表计算摘要，使用键排序、两空格缩进、末尾换行的 JSON。范围包括审计导入器、归一化和证书代码、Lean 模块、Lake 配置和工具链选择。Git 可用时 `checkoutHead` 记录当前提交，即使工作区有修改。复验会比较两者。若源码不同于该提交，需要另存源码快照。上游采集软件和已安装的二进制文件不在摘要范围内。

复验从原始输入重建所有文件，逐一比对文件名和字节，重新构建 `CCTP.Audit`，只把本地重新生成的源码交给 `lean --trust=0`。收到的证据目录不能指定编译路径，也无法提供可执行代码。证据中会以明文保留地址和账务读数，请像原始导出文件一样妥善保管。

[Lean 审计](../CCTP/Audit.lean) 对照预期配置和观测到的部署身份，检查调用前后快照的数量，并用加法等式核对付款人扣款、供应量变化、收款人和费用账户入账以及 nonce 状态。每个通过核验的重试均保持目标端四项读数不变。ABI 提取、部署配置来源、读数时机、相邻调用之间的连续性、交易真实性和输入历史的完整性仍需外部保证。能够同时替换证据与可信摘要的人仍可生成新的证据。

### 跨批次重叠

可重复传入 `--window`，最多八个批次、合计 64 条成功回执。每个输入文件最多 4 MiB。以下反例重复使用同一批次。

```sh
out=$(mktemp -d)
set -- --window config/local-deployment.json examples/raw/good.calls.json examples/raw/good.journal.json
python3 -S scripts/audit.py "$@" "$@" --write "$out/overlap"   # 预期退出码 1
```

两个批次单独都通过，合并后有两组重复键。`first` 和 `again` 是将各批次的**成功**回执顺次连接后的下标，从 0 开始。回滚的重试不计入。键由目标 EVM 链 ID、目标 transmitter 地址和完整 32 字节 nonce 组成。更换源端合约不会分隔目标端 nonce 空间。更换目标链或目标 transmitter 则会。钩子订单号只在各自批次内检查唯一性。

`scripts/check.sh --evm` 还会合并刚采集的 baseline 和 good 两个批次。两个独立的本地 EVM 都重置到相同部署地址，重复使用了一个 nonce。两者各自通过，合并成同一份历史时会被拒绝。这是人为构造的导出重叠测试，不代表公开链上发生了重放。工具也不会维持跨运行的 nonce 数据库。

退出码 0 表示批次满足规范，1 表示确认存在对账错误或重复键。两种情况都可生成证据供复验。部署不匹配、输入不合规、证据目录或代码版本变化、复验失败均返回 2。证据目录须专用于生成的文件。

## 归一化格式

顶层只包含整数 `version`（值为 1）、`route` 对象和四个数组，每个数组最多 16 项。JSON 数字是非负整数，域编号和确认等级为 uint32，订单号为 uint64，nonce 使用状态为 0 或 1，代币数量为 uint256。十六进制值使用 `0x` 前缀。地址、nonce、完整消息和消息体的长度分别为 20、32、384 和 236 字节。拒绝重复字段、额外字段、浮点数和错误长度。输入上限 4 MiB，证书上限 16 MiB。

| 字段 | 内容 |
|---|---|
| `route` | 源域 `source`、目标域 `destination`、目标链 `destinationChainId`、两端 TokenMessenger 地址 `sender` 和 `receiver`、注册的 `burnToken`、`mintToken` 及 `feeRecipient` |
| `burns[]` | MessageSent 的 `message`、钩子中的 `order`、`depositor`、`beneficiary`、`amount`、`maxFee`、`minimum`、授权的目标端 `caller`（零表示无限制）、付款人余额减少量 `debit` 和总量减少量 `destroyed` |
| `receipts[]` | 目标端 `message`、`block`、实际 `caller`、`source`、`sender`、`nonce`、实际 `finality`、事件中的 `body`、铸造事件的 `beneficiary`、`token`、`net`、`fee` 及下列五个状态字段 |
| 状态字段 | 收款余额、费用余额、总量的增加值 `credit`、`collected`、`issued`，以及 nonce 使用状态 `before` 和 `after` |
| `retries[]` | `message`、`reason`、日志数 `logs` 和五个状态字段。归一化原因可用 `Nonce already used`、`other revert` 或 `success`，只有第一种且代币没有变动时才可能通过。 |
| `journal[]` | `order`、完整的 `nonce`、`beneficiary`、`net`、目标端 `chainId` 和 `token` |

## 消息字节和核验边界

[Circle 技术指南](https://developers.circle.com/cctp/references/technical-guide)说明了[消息头](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/messages/v2/MessageV2.sol)和[销毁消息体](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/messages/v2/BurnMessageV2.sol)。下表使用从完整消息起算的字节偏移。除下列四个初始为零的字段之外，源端和目标端的值必须一致。

| 起点 | 长度 | 中继填充值 |
|---:|---:|---|
| 12 | 32 | 在给定目标端批次内唯一的非零 nonce |
| 144 | 4 | 实际确认等级 |
| 312 | 32 | 实际费用，不得高于 maxFee |
| 344 | 32 | 过期高度，为零或严格大于观测到的目标端区块高度 |

应使用 Solidity 读到的 `block.number`，它可能不同于页面显示的 L2 高度。钩子从字节 376 开始。所有地址在高位的填充字节均为零。为单独测量余额变化，费用账户不得兼作收款人。

[Python](../scripts/model.py) 顺次解码字段，[Lean](../CCTP/Wire.lean) 依据偏移读取。两种复算结果不一致时无法签发证书。报告给出每类检查结果、账本多重集差异和 nonce 的低位值。如果回执本身未通过检查，`missing` 和 `unexpected` 仅代表已有回执投影与账本之间的差异，应先排查回执。
