# 本地知识库与来源
原材料：[正式双岗位题库 Excel](../data/raw/知面_题库.xlsx)。请查看“题库填写”页：B 列岗位、E 列知识模块、F 列问题、G 列参考思路、H 列评分要点、I 列追问方向、J 列参考资料。统计口径是 200 道正式题，不把填写示例计入。
[逐题参考链接索引](SOURCES.tsv) 由 J 列提取，仅包含定位信息和链接，不附第三方文章全文。
- [导入 Excel](../backend/scripts/import_question_bank.py)、[构建知识版本](../backend/scripts/seed_knowledge.py)、[入库映射](../backend/app/services/knowledge_seed.py)、[分块和向量检索](../backend/app/rag/)。
- 当前服务从题库构建本地索引，并不随源码分发带有会话数据的 SQLite 库。每道题衍生关联知识文档；本地哈希向量模式不等于商业 Embedding 服务已验证。
- 部分历史交付包含另一套 16 篇扩展材料；不将未接入本候选的数据伪称为正式演示数据。引用链接的权利仍归相应权利人。