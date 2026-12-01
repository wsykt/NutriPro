# Prompt 覆盖目录

往本目录放 JSON 文件即可替换某个 prompt 模板，**不需要重新发版**。
这也是回滚手段：改 `percent` 或删文件，立即回到代码里的基线版本。

## 文件名约定

```
{func_type}.{mode}.json
```

- `func_type`：`qa` / `diet_plan` / `food_recommend` / `exercise` / `recipe` / `report`
- `mode`：`cloud`（C 方案云端模板）或 `rewrite`（A 方案本地改写模板）

例：`qa.cloud.json`、`diet_plan.rewrite.json`

## 文件格式

```json
{
  "version": "v2-tighter-prompt",
  "text": "……完整模板，占位符与代码里的一致……",
  "percent": 10,
  "enabled": true
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `text` | 是 | 模板全文。占位符必须与调用方 `.format()` 传入的参数吻合，否则运行时报 `KeyError` |
| `version` | 否 | 版本标识。缺省时按 `text` 内容哈希自动生成（`h` + sha1 前 10 位） |
| `percent` | 否 | 灰度比例（0–100）。`100` = 全量生效；`1–99` = 按 user_id 稳定分桶；`0` = 不生效 |
| `enabled` | 否 | 设为 `false` 可临时停用而不删文件 |

## 三种典型操作

**小流量灰度**

```json
{"version": "v2", "text": "...", "percent": 10}
```

**提升为新基线**（灰度验证通过后）

```json
{"version": "v2", "text": "...", "percent": 100}
```

**回滚**（改这一处即可，无需发版）

```json
{"version": "v2", "text": "...", "percent": 0}
```

## 验证改动的效果

所有经过 registry 取用的模板，其版本号都会写入 trace 的 `prompt_version` 列：

```bash
# 看当前生效版本
python -c "from prompts import registry; print(registry.active_versions())"

# 灰度期间按版本对比护栏阻断率与评测覆盖
curl "http://127.0.0.1:8002/api/v1/observability/traces?limit=200"
```

> 注意：修改模板内容会**自动产生新版本号**。这是有意的 ——
> 忘记手动升版本号是必然会发生的事，让机器来做更可靠。
