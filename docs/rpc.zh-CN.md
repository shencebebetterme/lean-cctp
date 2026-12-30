# 用客户的 EVM 导出核验 CCTP V2

[English](rpc.md) · [Lean 证明](../CCTP/RPC.lean) · [ABI 编码](../CCTP/RPC/ABI.lean) · [输入解析](../scripts/rpc_data.py)

本入口核对同一路由在一个已选时间窗口里的源链销毁与目标链到账。客户提供独立留存的部署配置、源链导出、目标链导出和入账流水。验收全程只读本地文件，不发起网络请求。

普通 `depositForBurn` 也可以通过[离线接口响应核验](iris.zh-CN.md)从商户源交易哈希和 GET 存档生成所需的 `links`。只使用联合验收通过的结果。下文的手工登记路径仍可用。

## 运行验收

在项目根目录使用 Lean 4.35.0 和 Python 3.10 或更高版本。将示例目录换成同样结构的客户导出即可。

```sh
lake build
d=examples/rpc
out=$(mktemp -d)
set -- "$d/deployment.json" "$d/source.json" "$d/destination.json" "$d/journal.json"
python3 -S scripts/rpc.py "$@" --write "$out/bundle"
python3 -S scripts/rpc.py "$@" --verify "$out/bundle"
```

| 退出码 | 含义 | 处理方式 |
|---:|---|---|
| 0 | Lean 已接受完整 RPC 窗口 | 留存四份原始输入和整套证书 |
| 1 | Lean 已证明窗口无效 | 核查为假的检查项，暂缓入账 |
| 2 | 格式不合法、场景不支持、证书与输入不符或工具失败 | 检查输入与工具链 |
| 3 | 交易、回执、区块定位缺失，或后继区块不足 | 等待完整证据，暂缓入账 |

任何非零退出码都不能作为新增入账的依据。如链分支发生变化，还应重新核对已经入账的记录。待定不表示交易从未发生。

`--write` 需要尚不存在的目录。输出包含 `Proof.lean`、`report.json`、`trace.json` 和 `credits.json`。证明绑定四份原始文件的 SHA-256 摘要及字节长度，报告另含输出文件摘要。即使只改了 JSON 格式也需要重新签发。验证时程序重新生成每份文件，逐字节比较后仅执行本地生成的证明。建议连同已审阅的代码版本一起留存。

**以顶层 `accepted` 为准。** `Replay.sample` 是旧版核算模型的投影。新证书保证 `RPCReplay.sample.trace = Replay.sample`。`RPCReplay.result` 验证额外的原始交易证据。拒绝时，`RPCReplay.refuted` 证明整个窗口无法满足条件。旧模型接受，或者 `credits.json` 中出现某笔记录，都不代表联合验收通过。

## 准备四份文件

使用 UTF-8 JSON，键名不可重复，不接受浮点数或非有限值。单份文件最多 4 MiB。请完整保留 uint256 精度。RPC 字段使用[以太坊 JSON-RPC](https://ethereum.org/developers/docs/apis/json-rpc/) 原始 `result` 中的值。数量采用无多余前导零的十六进制字符串，例如 `0x0` 和 `0x15`。地址是 20 字节，哈希及 ABI 数据字是 32 字节。业务配置里的计数和金额使用 JSON 整数。

### 1. 独立部署配置

参考[带 hook 的配置](../examples/rpc/deployment.json)和[普通转账配置](../examples/rpc-plain/deployment.json)。

- 文件格式的 `version` 为 1。`route.source`、`route.destination` 是 Circle 域编号。`sourceChainId` 和 `route.destinationChainId` 是 EVM 链编号。
- `route.sender` 和 `route.receiver` 是两端的 TokenMessenger 地址。另需登记两种代币、收费地址、源链 TokenMinter 和两端 MessageTransmitter。通过代理对外服务的合约请填写代理地址。
- `sourceDepth`、`destinationDepth` 是本地要求的最少**后继区块数**，必须为正。Circle 的最低和实际终局性阈值另行检查，当前配置支持 1000 与 2000。
- 采用 Circle FiatToken V2 时请填写 `destinationMinter`，核对额外的代币 Mint 事件参数。省略该字段则使用简化 ERC-20 事件布局。两端代币均须报告 6 位小数。
- 对 `depositForBurnWithHook`，hook 只包含一个非零的 8 字节大端无符号订单编号，省略 `links`。对普通 `depositForBurn`，每笔销毁都需在 `links` 中登记一条经独立核实的 `{order, transactionHash, nonce}`。使用源交易哈希及完整的目标 nonce。不能用到达顺序或金额相同推断这种对应关系。

同一个窗口使用同一种模式。普通模式为了兼容旧证明，会在 376 字节消息之后附加一个内部业务标签。[ABI 检查](../CCTP/RPC/ABI.lean) 在和真实输入、事件逐字节比较前去掉这 8 字节，保留原始的 376 字节消息和 228 字节消息体。该模式实际发送的 hook 为空。Lean 检查对应关系是否一一成立，订单归属本身需要外部业务证据。

### 2–3. 两端分支导出

参考[源链文件](../examples/rpc-plain/source.json)和[目标链文件](../examples/rpc-plain/destination.json)。

| 字段 | 所需证据 |
|---|---|
| `chainId` | 各自节点的 `eth_chainId` 返回值 |
| `anchor` | 窗口之前一个区块的 `eth_getBlockByNumber(height, false)` 结果。用其高度和哈希作为分支起点 |
| `blocks` | 从下一块开始到观察高度的每个区块头，按高度排列，包含交易哈希数组。保留空块和未选中的交易哈希 |
| `transactions` | 选中交易的 `eth_getTransactionByHash` 结果，保留 `input`、发送者、调用目标、原生币金额及区块和交易定位。需含 `chainId`，或受 EIP-155 保护的旧式交易 `v` |
| `receipts` | 对应 `eth_getTransactionReceipt` 结果，含状态和完整有序的日志。保留事件地址、topics、data、区块、交易哈希和所有下标。`removed` 为真时拒绝。已打包回执若省略此字段则按假处理 |
| `decimals` | 在锚点历史高度调用 `decimals()`，提供 `{token, blockHash, result}`。结果是完整 ABI 数据字 |
| `balances` | 源链用 `[]`。目标链每位收款人在锚点及后续每个区块均需一条 `{blockNumber, blockHash, token, account, result}`。结果为历史 `balanceOf(account)` 的完整 ABI 数据字 |

交易与回执可以分开排序。每笔选中交易的哈希必须在导出分支中唯一出现，且处于所声明的区块和下标。同一区块内，日志区间必须符合交易顺序，相邻交易的日志编号必须连续。前方或中间未选中的交易回执不在证明内，它们对日志起始编号的影响需要信任提供方。

每端最多 16 次选中调用、64 个后继区块、4096 个区块头交易位置。每份选中回执最多 12 条日志。合约创建、包装中继、批量调用、自定义长度 hook 以及附带其他代币转移的交易均不在当前配置内。收款账户在窗口内不能有未纳入核验的其他资产变动。

Lean 内核检查成功状态、调用人、目标、规范 ABI 输入和整个事件序列。覆盖 ERC-20 转账、可选授权、FiatToken 的额外 Burn 和 Mint、`MessageSent`、`DepositForBurn`、`MintAndWithdraw` 与 `MessageReceived`。事件顺序、宽度、填充和日志定位均需吻合。手续费转账必须和收款人转账分开。可选 Approval 的数值只表示授权额度，不能用作收款证明。

### 4. 独立入账流水

每条[账簿记录](../examples/rpc-plain/journal.json)含两个成员。

- `posting` 保存业务订单、完整 32 字节 nonce、收款地址、净额、目标链编号和代币地址。
- `key` 保存目标链的 `chainId`、`blockNumber`、`blockHash`、`transactionHash`、`transactionIndex`，以及**从零地址到收款人的 Transfer 在整个区块中的 `logIndex`**。哈希使用十六进制，其余四个数值使用 JSON 整数。

FiatToken 先发出代币 Mint 再发出 Transfer。样例每块只有一笔交易，因此收款 Transfer 的下标为 1。多笔交易共享区块时这个下标可能更大。请原样保留节点返回的下标，并使用独立账簿进行比较。用本程序预期的结果反向构造待审账簿会掩盖归属错误。

## 复现故障和链重组

```sh
d=examples/rpc
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/destination.json" examples/rpc-swapped.json  # 退出码 1
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/rollback.json" "$d/journal.json"            # 退出码 3
./scripts/check.sh
```

[故障模拟](../scripts/rpc_fault.py) 把按订单号排序的流水与按到达顺序排序的交易位置逐行拼接，只交换两条收款日志的定位。两份旧模型投影逐字节相同。[成对定理](../scripts/rpc_pair.lean.in) 证明仅凭这个投影，无法在所有输入上复现新验证器的判断。替代分支由 Ganache 恢复实际快照、再挖五个空块得到。离线测试还覆盖重复 nonce、领取区块恰好到期、代币或手续费错误、区块头替换、日志缺项与余额篡改。

## 重新运行合约

使用 Node 24、npm 和 Git。安装步骤下载固定版本的公开源码。合约只访问进程内的两条开发链。

```sh
npm ci --ignore-scripts --no-audit --no-fund
./scripts/fetch.sh
out=$(mktemp -d)
node scripts/capture_rpc.mjs "$out/hook"
node scripts/capture_rpc.mjs "$out/plain" --plain
diff -ru examples/rpc "$out/hook"
diff -ru examples/rpc-plain "$out/plain"
./scripts/check.sh --evm
```

[采集脚本](../scripts/capture_rpc.mjs) 在 Ganache 7.9.2 上通过 solc 0.7.6 部署 [Circle V2](https://github.com/circlefin/evm-cctp-contracts/tree/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2) 和代理。带 hook 样例使用 6 位小数测试代币。普通转账还通过 solc 0.6.12 编译 [FiatTokenV2_2](https://github.com/circlefin/stablecoin-evm/tree/405efc100c016ed1a437063b6274b4e24ea7b8b1)，链接 SignatureChecker 并在两端部署实现与代理。所有资产和角色均为本地模拟。[带 hook](../config/test-attestations.json) 和[普通转账](../config/plain-attestations.json) 两套向量是在本地用一次性开发证明者为固定模拟消息生成的公开测试数据。RPC 采集脚本只读取公开地址、消息和签名字节，复现无需签名密钥。较新的 Node 版本下 Ganache 可能自动回退到 JavaScript 实现。

要测试只读采集器，可从脚本导入 `withFixture`。其异步回调接收 `{source, destination, deployment, journal}`，通过 `source.provider` 和 `destination.provider` 访问进程内的 EIP-1193 节点。回调返回后程序生成替代分支、断开节点并返回五个 JSON 对象。第二个参数传入 `{plain: true}` 可选用 FiatToken 配置。

## 证明边界

[Valid.provenance](../CCTP/RPC.lean) 将每笔销毁与两端交易和具体事件字节关联起来。[Evidence.observed](../CCTP/RPC.lean) 证明每个观察高度都有对应收款人的余额读数，等于锚点余额加截至该高度的累计净额。旧格式投影中的供应量变化及 nonce 状态转移由事件语义推导。RPC 入口没有独立读取总供应量、收费账户余额或 usedNonces。需要这些读数时可参考[快照审计](trace.md#bind-the-original-evidence)。

部署登记、订单映射、RPC 导出、历史读数、区块哈希和选定分支的来源可信度需要调用方保证。Lean 核验内部一致性，不验证签名或 RPC 节点身份，不重算交易哈希，也不证明交易树包含关系、共识终局性、链上字节码等价性或跨独立导出窗口的全局防重。请独立留存已入账日志键和 nonce 历史。样例使用模拟数据，未声称 Circle 合约存在缺陷。
