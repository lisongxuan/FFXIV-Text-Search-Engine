import os
import csv
import pymysql
import configparser
import datetime

# 读取配置文件
config = configparser.ConfigParser()
config.read('config.txt')
# 获取数据库配置
db_config = config['database']
host = db_config['host']
port = int(db_config['port'])  # 端口号需要转换为整数
user = db_config['user']
password = db_config['password']
database = db_config['database']

# 获取用户输入的语言
language = input("请输入语言：")

# 获取用户输入的版本号
version = input("请输入版本号：")

# 将版本号中的小数点替换为下划线
versionReplaced = version.replace('.', '_')

# 获取用户输入的目录地址
directory = os.path.normpath(input("请输入目录地址："))

# 连接到MySQL数据库
db = pymysql.connect(host=host, user=user, password=password, database=database, port=port)
cursor = db.cursor()

# 使用语言和版本号共同构成表名
table_name = f"{language}_{versionReplaced}"

# 按语言选择全文索引分词器：
#   cn/jp（无空格分词）→ ngram；其它（en/de/fr/kr 等空格分词语言）→ 默认"词"分词器。
# 说明：ngram(2) 用于英文会把 nearly 整表命中（如长英文句命中 93%），故按语言拆分。
CJK_LANGUAGES = {"cn", "jp"}   # 如需 kr 也走 ngram，把 "kr" 加进来
FTS_PARSER = " WITH PARSER ngram" if language.strip().lower() in CJK_LANGUAGES else ""

# 检查表是否存在，如果不存在则创建
cursor.execute(f"SHOW TABLES LIKE '{table_name}'")
if cursor.fetchone() is None:
    cursor.execute(f"""
    CREATE TABLE {table_name} (
        id INT,
        name VARCHAR(255),
        data LONGTEXT,
        path VARCHAR(255),
        PRIMARY KEY (id, path),
        KEY idx_name (name),
        KEY idx_path (path)
    )
    """)

# 幂等补齐索引：FULLTEXT(ngram) + idx_name + idx_path。
# 新表在 CREATE 时已带 idx_name/idx_path；对导入前已存在的旧表，此处自动补加。
def ensure_index(index_name, ddl):
    cursor.execute(
        "SELECT COUNT(*) FROM information_schema.statistics "
        "WHERE table_schema=%s AND table_name=%s AND index_name=%s",
        (database, table_name, index_name))
    if cursor.fetchone()[0] == 0:
        cursor.execute(ddl)
        db.commit()
        print(f"已为 {table_name} 添加索引 {index_name}")

ensure_index('data', f"ALTER TABLE {table_name} ADD FULLTEXT(data){FTS_PARSER}")
ensure_index('idx_name', f"ALTER TABLE {table_name} ADD INDEX idx_name (name)")
ensure_index('idx_path', f"ALTER TABLE {table_name} ADD INDEX idx_path (path)")
# 严格等值查询加速：CRC32(data) 函数索引（供 strict_exact 使用，WHERE CRC32(data)=CRC32(:d) AND data=:d）
ensure_index('idx_crc', f"ALTER TABLE {table_name} ADD INDEX idx_crc ((CRC32(data)))")

# 幂等自愈：若已存在的 FULLTEXT(data) 分词器与本语言期望不符，则重建。
# 注意：必须"先建新索引 → 再删旧 → 再改名"，不能写成单条 `DROP INDEX data, ADD FULLTEXT KEY data (data)`：
#       同名同列的单条 ALTER 会被 MySQL 视为"未变更"而跳过，parser 不会改变；
#       而"先删后建"两步会有一段"没有 FULLTEXT 索引"的窗口，期间 MATCH 查询会报错。
def ensure_fts_parser():
    want_ngram = language.strip().lower() in CJK_LANGUAGES
    cursor.execute(f"SHOW CREATE TABLE {table_name}")
    ddl = cursor.fetchone()[1]
    has_ngram = "WITH PARSER `ngram`" in ddl or "WITH PARSER ngram" in ddl
    if has_ngram != want_ngram:
        cursor.execute(f"ALTER TABLE {table_name} ADD FULLTEXT KEY data_tmp (data){FTS_PARSER}")
        cursor.execute(f"ALTER TABLE {table_name} DROP INDEX data")
        cursor.execute(f"ALTER TABLE {table_name} RENAME INDEX data_tmp TO data")
        db.commit()
        print(f"已重建 {table_name} 的 FULLTEXT 分词器（期望 ngram={want_ngram}）")

ensure_fts_parser()

cursor.execute("SHOW TABLES LIKE 'versions'")
if cursor.fetchone() is None:
    cursor.execute("""
    CREATE TABLE versions (
        id INT AUTO_INCREMENT,
        language VARCHAR(255),
        version VARCHAR(255),
        run_date DATETIME,
        PRIMARY KEY (id)
    )
    """)

# 从数据库的folders表中查询出所有需要读取的目录名
cursor.execute("SELECT folder_name FROM folders")
folders_to_process = [row[0] for row in cursor.fetchall()]
print(f"需要处理的目录有：{folders_to_process}")

# 定义一个函数来遍历目录和子目录
def process_files(directory):
    batch_size = 1000  # 每批次插入的记录数
    batch_data = []  # 用于存储批量数据
    total_processed = 0  # 统计总共处理的记录数
  
    for foldername, subfolders, filenames in os.walk(directory):
        if any(foldername.startswith(os.path.join(directory, folder)) for folder in folders_to_process):
            for filename in filenames:
                if filename.endswith('.csv'):
                    filepath = os.path.join(foldername, filename)
                    relpath = os.path.relpath(filepath, directory)  # 获取文件的相对路径
                    file_row_count = 0  # 统计当前文件处理的行数
                
                    with open(filepath, 'r', encoding='utf-8') as f:
                        csv_reader = csv.reader(f)
                        # 跳过前三行
                        for _ in range(3):
                            next(csv_reader)
                    
                        for row in csv_reader:
                            try:
                                id = int(row[0])  # 尝试将id转换为整数
                            except ValueError:
                                print(f"Invalid id {row[0]} in file {relpath}, skipping this row.")
                                continue
                            name = row[1]
                            data = row[2]
                            # 如果data字段为空，则跳过这一行
                            if not data:
                                continue
                        
                            # 将数据添加到批量数据列表中
                            batch_data.append((id, name, data, relpath))
                            file_row_count += 1
                        
                            # 当批量数据达到指定大小时，执行批量插入
                            if len(batch_data) >= batch_size:
                                sql = f"INSERT IGNORE INTO {table_name} (id, name, data, path) VALUES (%s, %s, %s, %s)"
                                cursor.executemany(sql, batch_data)
                                db.commit()
                                total_processed += len(batch_data)
                                print(f"Batch inserted {len(batch_data)} records. Total: {total_processed}")
                                batch_data = []  # 清空批量数据列表
                
                    print(f"File {relpath} has been processed. Rows: {file_row_count}")  # 每读取一个文件输出一条日志
  
    # 处理剩余的数据（不足一个批次的数据）
    if batch_data:
        sql = f"INSERT IGNORE INTO {table_name} (id, name, data, path) VALUES (%s, %s, %s, %s)"
        cursor.executemany(sql, batch_data)
        db.commit()
        total_processed += len(batch_data)
        print(f"Final batch inserted {len(batch_data)} records. Total: {total_processed}")
  
    print(f"All files processed. Total records inserted: {total_processed}")
# 遍历目录和子目录
process_files(directory)
# 在versions表中插入一条记录
sql = "INSERT INTO versions (language, version, run_date) VALUES (%s, %s, %s)"
now = datetime.datetime.now()
cursor.execute(sql, (language, version, now))
db.commit()

# 关闭数据库连接
db.close()
