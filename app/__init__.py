"""Flask 应用工厂。"""

import os

from flask import Flask

from .db import close_db, get_db, init_db
from .routes import bp


def create_app(db_path=None):
    app = Flask(__name__)
    app.config["DB_PATH"] = db_path or os.environ.get(
        "MOSAIC_DB", os.path.join(os.getcwd(), "data", "mosaic.db"))
    os.makedirs(os.path.dirname(os.path.abspath(app.config["DB_PATH"])),
                exist_ok=True)
    app.teardown_appcontext(close_db)
    app.register_blueprint(bp)

    with app.app_context():
        init_db(get_db())

    @app.cli.command("init-db")
    def init_db_command():
        """显式初始化数据库（启动时已自动执行）。"""
        init_db(get_db())
        print("数据库已初始化:", app.config["DB_PATH"])

    return app
