# BATH CONTROL运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/hanger_tickets_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `sample_data/gauge_review_sample.json` | 量具校验日志、镀层签认和补测实绩样例 |
| `GET /api/platebath/overview` | 默认额度和样例处置 |
| `POST /api/platebath/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of` |
| `GET /api/platebath/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |
| `GET /api/platebath/review` | 样例班次的量具失准复核 |
| `GET /api/platebath/review/<单号>` | 每挂的处置和依据，含原签留查与补测单 |
| `POST /api/platebath/review` | 自备复核请求，`review` 必填，可同传 `records` 与 `as_of` |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

复核请求 `review` 含三组数组：`checks` 为校验日志（`gauge`、`day`、`passed`），`signoffs` 为镀层签认（`key`、`gauge`、`tank`、`day`、`reading`），`remeasures` 为排查实绩（`key`、`gauge`、`day`、`value`）。签认单号须在本批 `records` 中。排查实绩在拟合前屏蔽，不进训练和校准窗；失准时段经跨区偏移证实后，区间内读数一并停用原签，补测单按挂具去重，重试不重复发单。

```sh
docker compose exec -T app python -m platebath.entry evaluate --input sample_data/hanger_tickets_sample.json --capacity 9
```

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。
