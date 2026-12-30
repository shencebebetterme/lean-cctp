# 用 Circle 接口存档核验无 hook 的 CCTP 订单

[English](iris.md) · [原生 RPC 输入](rpc.zh-CN.md) · [Lean 证明](../CCTP/Iris.lean) · [离线入口](../scripts/iris.py)

直接调用 `depositForBurn` 时，链上消息没有商户订单号。商户提交交易时需要独立保留订单对应的**源交易哈希**。导入器从存档的 [Circle GET 响应](https://developers.circle.com/api-reference/cctp/all/get-messages-v2)中提取完整 nonce，连接源链销毁回执、目标交易实际使用的消息与签名字节，以及最终入账的 Transfer 日志。此入口拒绝手填的交易哈希与 nonce 对照表。

**样例来源**　HTTP 请求和响应是模拟的。底层销毁、铸币由两条本地 Ganache 私链上的 Circle 合约实际执行。[生成脚本](../scripts/iris_fixture.mjs)只读取原生 RPC 采集结果和公开测试签名字节，不读取商户订单、入账流水或旧版 links。这两笔模拟交易可通过还原原始消息唯一配对。客户核验流程要求独立保存查询路径、响应和商户源交易哈希，不能靠这种推断补齐证据。

## 在本地复验

使用 Lean 4.35.0 和 Python 3.10+，在本仓根目录执行。复验不需要 RPC 地址、API 密钥、签名服务、网络连接或 Node 环境。

```sh
set -eu
lake build
d=examples/iris
b=examples/rpc-plain
out=$(mktemp -d)
set -- "$d/registration.json" "$d/orders.json" "$b/source.json" \
  "$b/destination.json" "$b/journal.json" "$d/responses"
python3 -S scripts/iris.py "$@" --write "$out/iris"
python3 -S scripts/iris.py "$@" --verify "$out/iris"
cmp "$out/iris/deployment.json" "$b/deployment.json"
python3 -S scripts/rpc.py "$out/iris/deployment.json" "$b/source.json" \
  "$b/destination.json" "$b/journal.json" --write "$out/bridge"
```

| 退出码 | 结论 | 处理 |
|---:|---|---|
| 0 | `IrisReplay.result` 证明联合条件成立 | 新目录包含 `deployment.json`、`Proof.lean` 和 `report.json` |
| 1 | `IrisReplay.refuted` 证明联合条件不能同时成立 | 可留存反证和报告，不输出部署配置 |
| 2 | 输入格式异常、存在歧义、超出支持范围、凭证过期或工具失败 | 修复输入或重新获取原始证据 |
| 3 | 接口仍在等待、缺失最终观察、RPC 回执不足或后继区块不足 | 暂缓入账，补齐证据，无证明输出 |

只有**联合验收通过**后才能将结果交给下游。`--write` 要求新目录。`--verify` 从原始输入重新生成全部文件并逐字节比对，只运行重新生成的证明。报告记录每份输入的长度和摘要，包括此前未完成的轮询。请一并保留原始文件与仓库版本，即使只是重新格式化 JSON 也需要重新出证。

报告的 `matched` 矩阵按 `completedResponses` 文件名分行，按 `destinationTransactions` 交易哈希分列。真值表示该次响应中的完整消息和签名字节通过对应交易的匹配及过期检查。Lean 中的 `IrisReplay.matched` 证明这个矩阵。重复采集同一笔已经使用的响应不会增加入账笔数。

接入现有 [LeanFactory 入账流程](https://github.com/shencebebetterme/LeanFactory/tree/main/integrations/credit)时，将通过验收生成的 `deployment.json` 与原来的三份 `source.json`、`destination.json`、`journal.json` 放进 `bridge/`。接口存档凭证单独留存。只验证下游 RPC 凭证无法证明商户订单表或 GET 存档正确。这里生成的部署文件与[普通转账原样例](../examples/rpc-plain/deployment.json)逐字节一致。

## 接入自有导出

1. [部署登记](../examples/iris/registration.json)沿用 [RPC 登记字段](rpc.zh-CN.md)，**去掉** `links`。固定审核过的两条链、Circle 域、代币、合约和后继区块要求。
2. [商户订单](../examples/iris/orders.json)来自独立导出。每笔直接销毁一行，保存 `order` 非零 uint64 订单号、`transactionHash` 源交易完整 32 字节哈希、`depositor` 付款人、`maxFee` 费用上限、`beneficiary` 收款人、`net` 应收净额、目标 `chainId` 和 `token`。金额用六位小数代币的最小单位整数表示。不要从待查流水反推订单。
3. 保留[原生分支及六字段定位的入账流水](rpc.zh-CN.md)，含实际 calldata、完整回执、代币流转和历史余额。每批最多 16 笔直接销毁。转发包装合约、单笔多次销毁及自定义 hook 超出此入口范围。
4. 每个目录只放一份[清单](../examples/iris/responses/manifest.json)和采集器存下的原始 UTF-8 JSON 响应正文。每次轮询用独立的简单文件名。目录合计上限 4 MiB，最多 64 次观察。其他 JSON 输入每个文件不超过 4 MiB。使用普通文件，禁止重复键和浮点数。

```json
{
  "version": 1,
  "origin": "synthetic-local",
  "requests": [{
    "method": "GET",
    "path": "/v2/messages/0?transactionHash=0xdb8f45ff0632d7086c2c25c24016a920abd0f3bd733a689dd103fc5d1d46ae84",
    "httpStatus": 200,
    "file": "fast.json"
  }]
}
```

上面只展示一次请求。请按采集顺序保留所有查询。真实导出用 `origin` 记录采集来源 `iris-api.circle.com` 或 `iris-api-sandbox.circle.com`。示例的 `synthetic-local` 只用于模拟。验证程序不连接这些主机。路径中使用十进制 Circle 源域和一条完整交易哈希，不接受其他查询参数。凭据和 HTTP 请求头无需放入导出目录。

兼容范围按 Circle 的 [OpenAPI 规格](https://developers.circle.com/openapi/cctp.yaml)中 `getMessagesV2` 的直接 EVM 调用子集设计。查阅版本的 SHA-256 为 `10842be2a3a16496fa6428853f337b1fc8f7f1bb7f1a6926720dfa3ddebaae8e`。完成的[响应正文](../examples/iris/responses/fast.json)须含 `sourceTxHash` 和仅一条记录的 `messages`。其中 `status` 为 `complete`，`cctpVersion` 为 2，原始消息为 376 字节，证明由 1 至 16 个 65 字节单元组成。`eventNonce` 必须等于消息中的完整 nonce。允许 32 字节十六进制字符串或规范的无符号十进制字符串，拒绝截短的十六进制编号。

`decodedMessage` 和内层 `decodedMessageBody` 可以缺省或为 null。提供的非空字段逐项与 [V2 原始格式](https://developers.circle.com/cctp/references/technical-guide)比对，包括 228 字节消息体、各地址、终局性、金额、费用上限、已收费用及到期区块。金额、域用十进制字符串。EVM 地址为 20 字节或补零到 32 字节。hook 必须为空。若有目标交易哈希，它必须指向实际铸币交易。非空的转发状态只支持 `COMPLETE`。

## 等待、重签和过期

404、空消息数组、`pending_confirmations` 和 `pending` 表示仍待确认。等待中的证明可为 null 或 `PENDING`，不含消息字节。若同一请求最后一次仍未完成，之前的完成响应不能覆盖该状态。参见 [Circle 排障指南](https://developers.circle.com/cctp/howtos/troubleshoot-transfers)。

重签时保留历次完整响应。各版本的原始销毁意图、nonce 和实际收费必须一致。到期区块、签名字节和实际终局性可在策略范围内变化。必须在**同一份响应**中同时找到目标交易实际提交的消息和签名。只留重签后的新版本，如果其中字节已改变，就无法据此核验早前铸币。核验结果仅说明版本之间一致，不证明 Circle 曾授权某次变更。

非零到期高度要求铸币执行高度严格小于它。按实际执行时的高度判断，之后观察到的链尖可以超过到期高度。本入口要求合约看到的 `block.number` 与导出的 RPC 高度相同。若目的链按另一条 L1 的高度判断过期，不能直接套用，参见 [Circle 的高度说明](https://developers.circle.com/cctp/references/technical-guide)。[本地演练](../scripts/iris_expiry.mjs)在回滚后 nonce 尚未使用的分支上复用两笔真实 calldata。[六次结果](../examples/iris/expiry.json)中，快速消息在 107 块通过，108 和 109 块被拒绝，到期字段为零的对照消息在三个高度均通过。

## 负例与合约重采

```sh
d=examples/iris
b=examples/rpc-plain
python3 -S scripts/iris.py "$d/registration.json" "$d/orders-swapped.json" \
  "$b/source.json" "$b/destination.json" "$b/journal.json" "$d/responses"  # 退出 1
./scripts/check.sh
# 按 RPC 手册安装固定版本的合约依赖后执行
./scripts/check.sh --evm
```

[故障样例](../examples/iris/orders-swapped.json)只交换两张等额订单的收款人。[成对证明](../scripts/iris_pair.lean.in)说明即使审计器看到了完整 RPC 窗口和全部接口响应，仍需要独立订单表才能作出联合判断。在线下执行的 `--evm` 测试[重建合约](rpc.zh-CN.md)，重新生成模拟接口存档、逐文件比对并复验过期边界。

## 证明边界

[Valid.link](../CCTP/Iris.lean) 为每条导出的部署关联项提供订单与实际使用的响应。`Evidence.connected` 从任一订单反向找到销毁原文、目标 calldata、费用守恒关系、唯一入账及历史余额。`Evidence.uniqueUse` 证明同一源交易的两个已使用版本必须对应同一组消息、签名字节和同一笔目标转账。

商户原始订单到源交易哈希的对应关系、合约登记、请求响应来源与顺序、RPC 真实性、分支选择和 JSON 导入器需要外部保证。Lean 检查完整观察的结构化内容。文件处理、解析、待定分类、摘要比对在 Lean 外完成。验证器不认证 HTTP 主机或签名，不证明共识终局性，也无法识别超出给定输入的遗漏。仍需保持[原生 RPC 验证前提](rpc.zh-CN.md)与独立的已入账 nonce 历史。测试用的重签变体仅为未另行签名的模拟数据。整个演练没有公链交易或真实资金。
