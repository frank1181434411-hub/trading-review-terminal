from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade():
    op.execute("ALTER TABLE trades ADD COLUMN finance_terms TEXT CHECK(json_valid(finance_terms))")
    op.execute("ALTER TABLE executions ADD COLUMN finance_snapshot TEXT CHECK(json_valid(finance_snapshot))")
    op.execute("ALTER TABLE cash ADD COLUMN fx_snapshot TEXT CHECK(json_valid(fx_snapshot))")
    op.execute("""CREATE TABLE finance_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL REFERENCES trades,
        timestamp_utc_ms INTEGER NOT NULL, reason TEXT NOT NULL,
        previous TEXT NOT NULL CHECK(json_valid(previous)), revised TEXT NOT NULL CHECK(json_valid(revised))
    )""")
    op.execute("CREATE INDEX finance_corrections_trade ON finance_corrections(trade_id,id)")
    op.execute("""CREATE TABLE risk_stops (
        id INTEGER PRIMARY KEY AUTOINCREMENT, trade_id INTEGER NOT NULL REFERENCES trades,
        timestamp_utc_ms INTEGER NOT NULL, timestamp TEXT NOT NULL, price TEXT, fx_snapshot TEXT
    )""")
    op.execute("CREATE INDEX risk_stops_trade ON risk_stops(trade_id,timestamp_utc_ms,id)")
    op.execute("""CREATE VIEW financial_verification_issues AS
        SELECT 'executions' AS table_name,id,trade_id,
          CASE WHEN finance_snapshot IS NULL THEN '旧成交缺少参数与汇率快照'
               WHEN json_extract(finance_snapshot,'$.verified')=0 THEN '历史合约规格待核实'
               WHEN json_type(finance_snapshot,'$.fees.account_fee') IS NULL THEN '历史默认费用规则待核实'
               ELSE '缺少有来源的历史汇率' END AS reason
        FROM executions WHERE finance_snapshot IS NULL OR json_extract(finance_snapshot,'$.verified')=0
          OR json_type(finance_snapshot,'$.fees.account_fee') IS NULL
          OR json_extract(finance_snapshot,'$.fx.rate') IS NULL
        UNION ALL
        SELECT 'trades',id,id,'旧主单缺少历史合约规格凭证' FROM trades
        WHERE finance_terms IS NULL AND basis_time IS NOT NULL
        UNION ALL
        SELECT 'cash',id,NULL,'旧资金流水缺少原币与汇率凭证' FROM cash WHERE fx_snapshot IS NULL""")

    op.execute("ALTER TABLE executions ADD COLUMN rebate TEXT NOT NULL DEFAULT '0'")
    op.execute("ALTER TABLE executions ADD COLUMN finance_result TEXT CHECK(json_valid(finance_result))")
