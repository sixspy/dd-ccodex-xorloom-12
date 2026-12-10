# Xorloom（45）— 数控主轴黑匣

**所属领域**：系统与存储
**子方向**：畸形字节流对抗编解码（定长梳状块 COMB + 异或校验带）

## 启动

```bash
docker compose up -d --build
```

浏览器访问 [http://127.0.0.1:14922](http://127.0.0.1:14922)
默认账号：`loom01` / `loom01`

本地开发（免容器）：

```bash
pip install -r requirements.txt
set XORLOOM_DB=data/xorloom.sqlite
uvicorn xorloom.app:app --app-dir backend --reload --port 14911
```

## 页面

登录、梳状块投喂、切削迹预览、正式切削册、废块匣、温升内存板

## 断在齿边界（刀 12）行为

字节流在齿边界截断、留下不足一条记录的半齿时：

- **解析层**：半齿不生成齿记录，只有字节事实（起点、已收/应收字节、缺字节）与 `boundary_break` 废因。半齿没有齿号、没有齿名。
- **预览面**：半齿以「断在齿边界·不具名」出现，计 0 个整齿，`bookable=false`。
- **废块匣**：半齿只以 `draft` 草稿落匣；普通废因不会重复落半齿行。
- **正式册**：带半齿的迹一律 `half_tooth_not_bookable`，正式册零增；对齐确认（补全字节）后一次性入账完整齿，半齿草稿转 `aligned`、绝不晋升。
- **争用**：同一流两台织机同时提交，唯一索引只放行一行，另一台 `loom_contention`，不追加第二行。
- **温升内存板**：采样含半齿时无论内存是否低于阈值，都不标齐套绿。
- **重放**：边界切断重放只由字节决定，多轮结果一致，不写正式册。

## 测试

```bash
pytest -q
```

## 帧机理

固定宽度 COMB 头（32 字节）+ 定宽 TOTH 齿记录；末字节为异或校验带。
非 TLV、非 SLIP/COBS、非分片位图。十五刀见 `CUTS.md`。
