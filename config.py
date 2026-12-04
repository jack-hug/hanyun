import os
import sys

basedir = os.path.abspath(os.path.dirname(__file__))

WIN = sys.platform.startswith('win')
if WIN:
    prefix = 'sqlite:///'
else:
    prefix = 'sqlite:////'


# 唯一数据源：表单 FileAllowed 与 allowed_file() 都引用这里，避免两份白名单漂移
PHOTO_EXTENSIONS = ('png', 'jpg', 'jpeg', 'gif', 'webp')

class BaseConfig:
    HY_ADMIN_EMAIL = 'karen@hanyunmold.com'
    # 仪表盘取用哪个站点的流量数据（与 tools/logstats.py 的 --site 一致）
    HY_SITE_KEY = 'hanyun'
    HY_NGINX_LOG = '/var/log/nginx/hanyunmold.access.log'
    HY_SITE_HOSTS = ('hanyunmold.com', 'www.hanyunmold.com')
    HY_PRODUCT_PER_PAGE = 12
    HY_PHOTO_PER_PAGE = 12
    HY_MESSAGE_PER_PAGE = 15
    HY_UPLOAD_PATH = os.path.join(basedir, 'uploads')
    if not os.path.exists(HY_UPLOAD_PATH):
        os.mkdir(HY_UPLOAD_PATH)

    SECRET_KEY = os.getenv('SECRET_KEY')
    # 整请求上限（多图上传是总和）；单张限制见 HY_MAX_PHOTO_SIZE
    MAX_CONTENT_LENGTH = 20 * 1024 * 1024
    HY_MAX_PHOTO_SIZE = 3 * 1024 * 1024

    MAIL_SERVER = os.getenv('MAIL_SERVER')
    MAIL_USE_SSL = True
    MAIL_PORT = 465
    MAIL_USERNAME = os.getenv('MAIL_USERNAME')
    MAIL_PASSWORD = os.getenv('MAIL_PASSWORD')
    MAIL_DEFAULT_SENDER = os.getenv('MAIL_USERNAME')



    CKEDITOR_ENABLE_CSRF = True
    CKEDITOR_SERVE_LOCAL = True
    CKEDITOR_PKG_TYPE = 'standard'
    CKEDITOR_HEIGHT = 200
    CKEDITOR_FILE_UPLOADER = 'upload'  # ckeditor上传图片的函数

    ALLOWED_EXTENSIONS = set(PHOTO_EXTENSIONS)
class DevelopmentConfig(BaseConfig):
    WTF_CSRF_ENABLED = True
    SQLALCHEMY_DATABASE_URI = prefix + os.path.join(basedir, 'data-dev.db')


class TestingConfig(BaseConfig):
    TESTING = True
    WTF_CSRF_ENABLED = False
    SQLALCHEMY_DATABASE_URI = 'sqlite:///'


class ProductionConfig(BaseConfig):
    WTF_CSRF_ENABLED = True
    DEBUG = False
    SQLALCHEMY_DATABASE_URI = os.getenv('DATABASE_URL', prefix + os.path.join(basedir, 'data.db'))


config = {
    'development': DevelopmentConfig,
    'testing': TestingConfig,
    'production': ProductionConfig
}
