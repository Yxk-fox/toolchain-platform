# 数据备份 - 2026-12-22 22:59:29

- **备份时间**：2026-12-22T22:59:29
- **备份目录**：`/home/fox/toolchain-platform/ck/data/bk/2026/12/22`
- **保留天数**：7 天
- **模块数量**：8

## 备份文件列表

| 文件 | 模块 | 大小 | SHA256（前16位） | 记录数 |
|---|---|---|---|---|
| `userdata.json` | user | 4.83 KB | `adfc0fc0d46702d5` | users=9, tokens=3, permission_grants=0 |
| `appdata.json` | app | 94.34 KB | `15aea255dbb9850f` | tools=212, categories=2, tool_company_groups=13, favorites=3, user_favorites=3, history=50, quick_entries=0, user_quick_entries=0 |
| `errordata.json` | error | 4.27 MB | `0c674274bcb6f33f` | alerts=500, inspection_history=1000, recycle_requests=0, env_health=28 |
| `servicedata.json` | service | 12.99 KB | `f8b0988be8e5c2b4` | services=18, service_dependencies=0 |
| `envdata.json` | env | 8.99 KB | `891963f0370155d8` | envs=28, env_groups=3 |
| `programdata.json` | program | 4.38 KB | `7a597317da53afee` | programs=7, program_categories=4, scripts=0 |
| `toolboxdata.json` | toolbox | 2.17 KB | `653e0b4a5a404e8c` | toolbox_groups=9, mine_groups=10 |
| `settingsdata.json` | settings | 491 B | `cb8611c53106a033` | settings=4, menu_order=12, api_config=4 |

## 恢复方式

1. 停止后端服务
2. 将所需 `.json` 文件复制回 `backend/` 目录（覆盖现有文件）
3. 重启服务

## 自动清理

超过 7 天的备份目录（按日期计算）会被自动删除。