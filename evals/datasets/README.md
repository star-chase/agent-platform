# 数据集说明（Upworthy Research Archive）

本目录用于存放裁判校准基准数据集：

1. **真实公开数据集（推荐）**：
   - 来源：Cornell University — *The Upworthy Research Archive*（CC BY 4.0，DOI: `10.17605/OSF.IO/JD64P`）
   - 论文：Matias, J. N., Munger, K., Aubin Le Quere, M. S. A., & Ebersole, C. R. (2021). *Nature Scientific Data*.
   - 一键拉取并筛选 150 对统计显著 A/B 标题（`p < 0.01`, `impressions >= 1000`）：
     ```bash
     python -m evals.fetch_upworthy --download --limit 150
     python -m evals.upworthy_calibration --mode record
     # 之后任何开源用户都可以零成本回放：
     python -m evals.upworthy_calibration --mode replay
     ```
2. **离线 CI 管线冒烟文件 `upworthy_schema_smoke.jsonl`**：
   - **仅用于**无网络/未下载全量 CSV 时的格式与偏差统计代码测试（明确标记 `synthetic_ci_smoke_not_real_upworthy`），**绝不当作真实人类点击校准结论使用**。
3. **跨语言与跨品类声明**：
   - Upworthy 为英文内容标题 A/B 测试，仅用于校准盲评裁判的相对排序能力与抗位置偏差水平（`position_consistency_rate`）。
