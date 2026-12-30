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
