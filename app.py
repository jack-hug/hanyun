import json
import mimetypes
import os
import shutil
import uuid
from datetime import datetime, date, timedelta

import click
from faker import Faker
from flask import Flask, render_template, redirect, url_for, current_app, flash, request, send_from_directory, abort
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import OperationalError
from flask_wtf import FlaskForm
from flask_wtf.file import FileField, FileAllowed

from config import config, PHOTO_EXTENSIONS
from wtforms import StringField, PasswordField, BooleanField, SubmitField, TextAreaField, SelectField
from wtforms.validators import DataRequired, Length, EqualTo, ValidationError
from flask_wtf.csrf import CSRFProtect
from flask_ckeditor import CKEditor, CKEditorField, upload_fail, upload_success
from flask_moment import Moment
from flask_mail import Mail
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import LoginManager, UserMixin, current_user, login_user, login_required, logout_user
from flask_migrate import Migrate
from flask_bootstrap import Bootstrap5
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.middleware.proxy_fix import ProxyFix

from emails import send_new_message_email

from dotenv import load_dotenv

load_dotenv('.env')

# Python 的 mimetypes 不认识 .webp（3.9 / 3.12 均为 None），
# 不注册的话静态图片会以 application/octet-stream 返回
mimetypes.add_type('image/webp', '.webp')

app = Flask(__name__)
# 部署在 nginx 之后：让 request.remote_addr/scheme/host 反映真实客户端
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

config_name = os.environ.get('FLASK_CONFIG', 'development')
app.config.from_object(config[config_name])

db = SQLAlchemy(app)
fake = Faker()
csrf = CSRFProtect(app)
ckeditor = CKEditor(app)
moment = Moment(app)
mail = Mail(app)
migrate = Migrate(app, db)
bootstrap = Bootstrap5(app)
# 注意：app 只能作为关键字参数传入。位置传参会被当成 key_func，
# 结果是 storage/app 全为 None，所有限流静默失效（历史遗留问题即此）。
limiter = Limiter(
    app=app,
    key_func=get_remote_address,
    # 全站兜底阈值，仅用于拦截粗暴刷量；调高避免误伤真人访客与搜索引擎爬虫
    default_limits=["5000 per day", "2000 per hour"],
    storage_uri="memory://",
    # 静态资源由 Flask 直接提供（nginx 未接管 /static/），不占用限流配额
    default_limits_exempt_when=lambda: request.endpoint == "static"
)

login_manager = LoginManager(app)
login_manager.login_view = 'login'
login_manager.login_message = '请先登录'
login_manager.login_message_category = 'info'


@login_manager.user_loader
def load_user(user_id):
    return Admin.query.get(int(user_id))


def random_filename(filename):  # 图片随机命名
    ext = os.path.splitext(filename)[1]
    new_filename = uuid.uuid4().hex + ext
    return new_filename


def save_uploaded_files(request_files, product):  # 封装上传图片函数
    photos = []
    limit = current_app.config['HY_MAX_PHOTO_SIZE']
    for f in request_files.getlist('photos'):
        if not f or not f.filename:
            continue
        if f.content_length is not None and f.content_length > limit:
            flash(f'文件 {f.filename} 过大，上传的文件大小不能超过3MB')
            continue
        if not allowed_file(f.filename):
            flash(f'文件 {f.filename} 类型不支持，仅允许 ' + '/'.join(PHOTO_EXTENSIONS))
            continue
        filename = random_filename(f.filename)
        f.save(os.path.join(current_app.config['HY_UPLOAD_PATH'], filename))
        photo = Photo(
            filename=filename,
            product=product
        )
        photos.append(photo)
    return photos


class Product(db.Model):  # 产品表
    __tablename__ = 'product'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    price = db.Column(db.Float)
    material = db.Column(db.String(200))
    level = db.Column(db.String(200))
    oem = db.Column(db.String(200))
    content = db.Column(db.Text())
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    clicks = db.Column(db.Integer)

    category_id = db.Column(db.Integer, db.ForeignKey('category.id'))


class Photo(db.Model):  # 图片表
    __tablename__ = 'photo'
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(100))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    product_id = db.Column(db.Integer, db.ForeignKey('product.id'))
    product = db.relationship('Product', backref=db.backref('photos', lazy='dynamic', cascade='all, delete-orphan'))
    source = db.Column(db.String(200), default='form')  # 区别图片来源


class About(db.Model):  # 关于我们表
    __tablename__ = 'about'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(20))
    content = db.Column(db.Text())
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)


class Advantage(db.Model):  # 优势表
    __tablename__ = 'advantage'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50))
    content = db.Column(db.Text())
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)


class Message(db.Model):  # 留言表
    __tablename__ = 'message'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50))
    email = db.Column(db.String(50))
    content = db.Column(db.Text())
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)


class WebsiteInfo(db.Model):  # 网站信息表
    __tablename__ = 'website_info'
    id = db.Column(db.Integer, primary_key=True)
    quick_information = db.Column(db.Text(),
                                  default='Hanyun mold have more than 10 years of experience<br> in making slide core units.')
    company_name = db.Column(db.String(100), default='Shenzhen Hanyun Mold Co.,Ltd')
    company_address = db.Column(db.String(100))
    company_phone = db.Column(db.String(100))
    company_email = db.Column(db.String(100), default='karen@hanyunmold.com')

    skype = db.Column(db.String(100))
    facebook = db.Column(db.String(100))
    twitter = db.Column(db.String(100))
    line = db.Column(db.String(100))


class Admin(db.Model, UserMixin):  # 管理员表
    __tablename__ = 'admin'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20))
    password_hash = db.Column(db.String(128))

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def validate_password(self, password):
        return check_password_hash(self.password_hash, password)


class Category(db.Model):
    __tablename__ = 'category'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50))
    description = db.Column(db.Text())

    products = db.relationship('Product', backref='category')


class TrafficDaily(db.Model):
    """nginx 日志的按日聚合结果，由 tools/logstats.py 写入。

    表结构与脚本内的 DDL 必须保持一致（脚本用原生 sqlite3 建表，
    这里只是映射，不参与迁移）。
    """
    __tablename__ = 'traffic_daily'
    id = db.Column(db.Integer, primary_key=True)
    site = db.Column(db.String(20), index=True)
    stat_date = db.Column(db.Date, index=True)
    pv = db.Column(db.Integer, default=0)          # 全部请求（含静态资源）
    page_pv = db.Column(db.Integer, default=0)     # 页面请求
    human_pv = db.Column(db.Integer, default=0)    # 真人页面请求
    uv = db.Column(db.Integer, default=0)          # 真人独立 IP
    bot_req = db.Column(db.Integer, default=0)     # 爬虫/脚本/扫描
    s404 = db.Column(db.Integer, default=0)
    s5xx = db.Column(db.Integer, default=0)
    scan_hits = db.Column(db.Integer, default=0)   # 漏洞探测次数
    avg_rt = db.Column(db.Float, default=0)        # 真人页面平均响应秒数
    top_paths = db.Column(db.Text)                 # JSON: [{p, n}]
    top_refs = db.Column(db.Text)                  # JSON: [{r, n}]
    updated_at = db.Column(db.DateTime)

    __table_args__ = (db.UniqueConstraint('site', 'stat_date',
                                          name='ux_traffic_site_date'),)


class EditProductForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired(), Length(1, 100)])
    category = SelectField('Category', coerce=int)
    price = StringField('Price', validators=[DataRequired(), Length(1, 20)])
    material = StringField('Material', validators=[Length(0, 200)])
    level = StringField('Level', validators=[Length(0, 200)])
    oem = StringField('OEM/ODM', validators=[Length(0, 200)])
    content = CKEditorField('Content')
    photos = FileField('Product Photo:',
                       validators=[FileAllowed(list(PHOTO_EXTENSIONS),
                                               '仅支持 ' + '/'.join(PHOTO_EXTENSIONS))])
    submit = SubmitField('Submit')


class AddProductForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired(), Length(1, 100)])
    category = SelectField('Category', coerce=int)
    price = StringField('Price', validators=[DataRequired(), Length(1, 20)], default='0.0')
    material = StringField('Material', validators=[Length(0, 200)], default='silicone')
    level = StringField('Level', validators=[Length(0, 200)], default='High Quality')
    oem = StringField('OEM/ODM', validators=[Length(0, 200)], default='Welcome')
    content = CKEditorField('Content')
    photos = FileField('Product Photo:',
                       validators=[FileAllowed(list(PHOTO_EXTENSIONS),
                                               '仅支持 ' + '/'.join(PHOTO_EXTENSIONS))])
    submit = SubmitField('Submit')


class LoginForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired(), Length(1, 20)])
    password = PasswordField('Password', validators=[DataRequired(), Length(1, 128)])
    remember = BooleanField('Remember me')
    submit = SubmitField('Login')


class WebsiteInfoForm(FlaskForm):
    quick_information = TextAreaField('Quick Information', validators=[Length(0, 200)])
    company_name = StringField('Company Name', validators=[Length(0, 100)])
    company_address = StringField('Company Address', validators=[Length(0, 100)])
    company_phone = StringField('Company Phone', validators=[Length(0, 100)])
    company_email = StringField('Company Email', validators=[Length(0, 100)])
    skype = StringField('Skype', validators=[Length(0, 100)])
    facebook = StringField('Facebook', validators=[Length(0, 100)])
    twitter = StringField('Twitter', validators=[Length(0, 100)])
    line = StringField('Line', validators=[Length(0, 100)])
    submit = SubmitField('Submit')


class MessageForm(FlaskForm):
    name = StringField('Name', validators=[DataRequired(), Length(1, 20)])
    email = StringField('Email', validators=[DataRequired(), Length(1, 50)])
    content = TextAreaField('Content', validators=[DataRequired(), Length(1, 800)])
    submit = SubmitField('Submit')


class ChangePasswordForm(FlaskForm):
    current_password = PasswordField('Current Password', validators=[DataRequired(), Length(1, 128)])
    new_password = PasswordField('New Password', validators=[DataRequired(), Length(1, 128)])
    confirm_password = PasswordField('Confirm Password', validators=[DataRequired(), Length(1, 128),
                                                                     EqualTo('new_password',
                                                                             message='两次输入密码不一致!')])
    submit = SubmitField('Submit')

    def validate_new_password(self, new_password):
        if self.current_password.data == new_password.data:
            raise ValidationError('新密码不能和旧密码相同.')


class AddCategoryForm(FlaskForm):
    name = StringField('分类名称', validators=[DataRequired(), Length(1, 50)])
    description = TextAreaField('分类简介', validators=[Length(0, 500)])
    submit = SubmitField('Submit')


class EditCategoryForm(FlaskForm):
    name = StringField('分类名称', validators=[DataRequired(), Length(1, 50)])
    description = TextAreaField('分类简介', validators=[Length(0, 500)])
    submit = SubmitField('Submit')


@app.context_processor
def make_template_context():
    return dict(
        # products=Product.query.order_by(Product.id.asc()).all(),
        products=Product.query.order_by(Product.timestamp.desc()).all(),
        about=About.query.order_by(About.timestamp.desc()).first(),
        advantages=Advantage.query.order_by(Advantage.id.asc()).all(),
        websiteinfo=WebsiteInfo.query.order_by(WebsiteInfo.id.desc()).first(),
        messages=Message.query.order_by(Message.timestamp.desc()).all(),
        messageform=MessageForm(),
        categories=Category.query.order_by(Category.id.asc()).all(),
    )


def allowed_file(filename):
    return '.' in filename and \
        filename.rsplit('.', 1)[1].lower() in current_app.config['ALLOWED_EXTENSIONS']


@app.route('/', methods=['GET', 'POST'])
def index():
    products = Product.query.order_by(Product.id.asc()).limit(8).all()
    categories = Category.query.all()
    messageform = MessageForm()
    if messageform.validate_on_submit():
        message = Message(name=messageform.name.data, email=messageform.email.data, content=messageform.content.data)
        db.session.add(message)
        db.session.commit()
        flash('Message sent successfully!We will reply to you as soon as possible!', 'success')

        # send_new_message_email(messageform.email.data, messageform.content.data)
        messageform.name.data = ''
        messageform.email.data = ''
        messageform.content.data = ''
    return render_template('index.html', products=products, messageform=messageform, categories=categories)


@app.route('/category/<int:category_id>', methods=['GET', 'POST'])
def category(category_id):
    if category_id == 0:
        products = Product.query.order_by(Product.clicks.desc()).all()
        category = None
        return render_template('products.html', products=products, category_id=0, category=category)
    else:
        category = Category.query.get_or_404(category_id)
        products = Product.query.filter_by(category_id=category_id).all()
        return render_template('products.html', products=products, category_id=category_id, category=category)


@app.route('/company')  # 公司介绍
def company():
    return render_template('company.html')


@app.route('/contact', methods=['GET', 'POST'])  # 联系我们
def contact():
    messageform = MessageForm()
    if messageform.validate_on_submit():
        message = Message(name=messageform.name.data, email=messageform.email.data, content=messageform.content.data)
        db.session.add(message)
        db.session.commit()
        flash('Message sent successfully!We will reply to you as soon as possible!', 'success')

        # send_new_message_email(messageform.email.data, messageform.content.data)  暂停发邮件功能
        messageform.name.data = ''
        messageform.email.data = ''
        messageform.content.data = ''
    return render_template('contact.html', messageform=messageform)


@app.route('/product/<int:product_id>')  # 产品详情
def product(product_id):
    product = Product.query.get_or_404(product_id)
    recommends_products = Product.query.filter(Product.id != product_id).all()

    photo_list = product.photos.all()
    for p in recommends_products:
        p.photos = p.photos.all()
    product.clicks += 1
    db.session.commit()
    return render_template('product.html', product=product, recommends_products=recommends_products,
                           photo_list=photo_list)


@app.route('/technology', methods=['GET', 'POST'])
def technology():
    return render_template('technology.html')


# 后台管理页面
@app.route('/admin/products', methods=['GET', 'POST'])  # 后台
@login_required
def admin():
    products_length = Product.query.count()
    return render_template('admin.html', products_length=products_length)


@app.route('/admin/edit_product/<int:product_id>', methods=['GET', 'POST'])  # 编辑产品
@login_required
@limiter.exempt()
def edit_product(product_id):
    form = EditProductForm()
    product = Product.query.get_or_404(product_id)

    categories = Category.query.all()
    form.category.choices = [(category.id, category.name) for category in categories]

    if form.validate_on_submit():
        product.name = form.name.data
        product.category_id = form.category.data
        product.price = form.price.data
        product.material = form.material.data
        product.level = form.level.data
        product.oem = form.oem.data
        product.content = form.content.data
        product.timestamp = datetime.utcnow()
        db.session.commit()

        if 'photos' in request.files and request.files['photos'].filename != '':
            photos = save_uploaded_files(request.files, product)
            db.session.add_all(photos)
            db.session.commit()
        flash('修改成功.', 'success')
        return redirect(url_for('admin'))

    form.name.data = product.name
    form.category.data = product.category_id
    form.price.data = product.price
    form.material.data = product.material
    form.level.data = product.level
    form.oem.data = product.oem
    form.content.data = product.content
    return render_template('edit_product.html', form=form, product=product)


@app.route('/upload', methods=['POST'])  # 上传图片
@login_required
@limiter.exempt()
def upload():
    f = request.files.get('upload')
    if f is None or not f.filename:
        return upload_fail(message='No file uploaded!')
    if f.content_length is not None and f.content_length > current_app.config['HY_MAX_PHOTO_SIZE']:
        return upload_fail(message='File too large (max 3MB)!')
    if not allowed_file(f.filename):
        return upload_fail(message='File type not allowed!')
    filename = random_filename(f.filename)
    f.save(os.path.join(current_app.config['HY_UPLOAD_PATH'], filename))
    url = url_for('get_image', filename=filename)

    return upload_success(url=url)


@app.route('/admin/add_product', methods=['GET', 'POST'])  # 添加产品
@login_required
@limiter.exempt()
def add_product():
    form = AddProductForm()
    categories = Category.query.all()
    form.category.choices = [(category.id, category.name) for category in categories]

    if request.method == 'POST':
        if form.validate_on_submit():
            product = Product(
                name=form.name.data,
                category_id=form.category.data,
                price=form.price.data,
                material=form.material.data,
                level=form.level.data,
                oem=form.oem.data,
                content=form.content.data,
                clicks=0,
                timestamp=datetime.utcnow()
            )
            db.session.add(product)
            db.session.commit()

            if 'photos' in request.files and request.files['photos'].filename != '':
                photos = save_uploaded_files(request.files, product)
                db.session.add_all(photos)
                db.session.commit()
            flash('添加成功.', 'success')
            return redirect(url_for('admin'))

    return render_template('add_product.html', form=form)


@app.route('/delete_product/<int:product_id>', methods=['POST'])  # 删除产品
@login_required
@limiter.exempt()
def delete_product(product_id):
    product = db.get_or_404(Product, product_id)
    db.session.delete(product)
    db.session.commit()
    flash('删除成功.', 'success')
    return redirect(url_for('admin'))


@app.route('/delete_photo/<int:photo_id>', methods=['POST'])  # 删除图片
@login_required
@limiter.exempt()
def delete_photo(photo_id):
    photo = Photo.query.get_or_404(photo_id)
    db.session.delete(photo)
    db.session.commit()
    flash('图片删除成功.', 'success')
    return redirect(url_for('edit_product', product_id=photo.product_id))


@app.route('/uploads/<path:filename>')  # 获得上传图片
def get_image(filename):
    return send_from_directory(current_app.config['HY_UPLOAD_PATH'], filename)


@app.route('/admin/login', methods=['GET', 'POST'])  # 登录
# 只对 POST 计数：否则管理员打开登录页也消耗配额，会被自己锁住
@limiter.limit("5 per minute", methods=["POST"])
@limiter.limit("10 per 5 minutes", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    form = LoginForm()
    if form.validate_on_submit():
        username = form.username.data
        password = form.password.data
        remember = form.remember.data
        admin = Admin.query.filter_by(username=username).first()
        if admin is None or not admin.validate_password(password):
            flash('用户名或密码错误.', 'warning')
            return redirect(url_for('login'))
        login_user(admin, remember)
        flash('欢迎回来.', 'success')
        return redirect(url_for('dashboard'))
    return render_template('login.html', form=form)


@app.route('/logout', methods=['GET', 'POST'])  # 退出登录
@login_required
def logout():
    logout_user()
    flash('退出登录', 'success')
    return redirect(url_for('login'))


@app.route('/admin/websiteinfo', methods=['GET', 'POST'])  # 网站信息
@login_required
def websiteinfo():
    websiteinfo = WebsiteInfo.query.first()
    form = WebsiteInfoForm()
    if form.validate_on_submit():
        websiteinfo.quick_information = form.quick_information.data
        websiteinfo.company_name = form.company_name.data
        websiteinfo.company_address = form.company_address.data
        websiteinfo.company_phone = form.company_phone.data
        websiteinfo.company_email = form.company_email.data
        websiteinfo.skype = form.skype.data
        websiteinfo.facebook = form.facebook.data
        websiteinfo.twitter = form.twitter.data
        websiteinfo.line = form.line.data
        db.session.commit()
        flash('修改成功.', 'success')
        return redirect(url_for('websiteinfo'))
    form.quick_information.data = websiteinfo.quick_information
    form.company_name.data = websiteinfo.company_name
    form.company_address.data = websiteinfo.company_address
    form.company_phone.data = websiteinfo.company_phone
    form.company_email.data = websiteinfo.company_email
    form.skype.data = websiteinfo.skype
    form.twitter.data = websiteinfo.twitter
    form.facebook.data = websiteinfo.facebook
    form.line.data = websiteinfo.line
    return render_template('websiteinfo.html', form=form)


class AboutForm(FlaskForm):
    """About Us Form"""
    about_us = TextAreaField('关于我们内容', validators=[DataRequired(), Length(1, 3000)], render_kw={"rows": 20, "cols": 30})
    submit = SubmitField('Submit')

@app.route('/admin/change_about_us', methods=['GET', 'POST'])
@login_required
def change_about_us():
    change_about_us = About.query.first()
    form = AboutForm()
    if form.validate_on_submit():
        change_about_us.content = form.about_us.data
        db.session.commit()
        flash('修改成功.', 'success')
        return redirect(url_for('change_about_us'))
    form.about_us.data = change_about_us.content
    return render_template('change_about_us.html', form=form, change_about_us=change_about_us)


def _system_snapshot():
    """采集磁盘/内存/负载。非 Linux 环境缺项为 None，模板按缺省显示。"""
    snap = {'disk_pct': None, 'disk_free': None, 'mem_pct': None,
            'mem_total': None, 'load1': None}
    try:
        du = shutil.disk_usage(os.path.abspath(os.sep))
        snap['disk_pct'] = round(du.used / du.total * 100, 1)
        snap['disk_free'] = round(du.free / 1024 ** 3, 1)
    except OSError:
        pass
    try:
        values = {}
        with open('/proc/meminfo') as fh:
            for line in fh:
                key, _, rest = line.partition(':')
                values[key] = int(rest.split()[0])
        total, avail = values['MemTotal'], values['MemAvailable']
        snap['mem_pct'] = round((total - avail) / total * 100, 1)
        snap['mem_total'] = round(total / 1024 ** 2, 1)
    except (OSError, KeyError, ValueError, IndexError):
        pass
    try:
        snap['load1'] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        pass
    return snap


def _build_trend_chart(trend, width=640, height=190):
    """近 7 日趋势的 SVG 几何：PV 用柱（左轴），UV 用折线（右轴）。

    两条序列量级通常相差 5~10 倍，同轴会把 UV 压成一条线，
    所以 UV 走独立比例，由两个 y 轴标签分别说明。
    """
    pad_l, pad_r, pad_t, pad_b = 34, 34, 16, 26
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b
    count = len(trend) or 1
    pv_max = max([t['human'] for t in trend] + [1])
    uv_max = max([t['uv'] for t in trend] + [1])
    pv_top = pv_max * 1.15
    uv_top = uv_max * 1.15
    slot = plot_w / count
    bar_w = min(26.0, slot * 0.44)
    bars = []
    points = []
    for i, t in enumerate(trend):
        cx = pad_l + slot * (i + 0.5)
        bh = plot_h * t['human'] / pv_top
        uv_y = pad_t + plot_h - plot_h * t['uv'] / uv_top
        bars.append({
            'cx': round(cx, 1),
            'x': round(cx - bar_w / 2, 1),
            'y': round(pad_t + plot_h - bh, 1),
            'w': round(bar_w, 1),
            'h': round(max(bh, 1.5), 1),
            'uv_y': round(uv_y, 1),
            'label': t['label'],
            'pv': t['human'],
            'uv': t['uv'],
        })
        points.append('%s,%s' % (round(cx, 1), round(uv_y, 1)))
    return {
        'width': width, 'height': height,
        'pad_l': pad_l, 'pad_r': pad_r, 'pad_t': pad_t, 'pad_b': pad_b,
        'plot_w': round(plot_w, 1), 'plot_h': round(plot_h, 1),
        'base_y': round(pad_t + plot_h, 1),
        'mid_y': round(pad_t + plot_h / 2, 1),
        'right_x': width - pad_r,
        'bars': bars,
        'uv_points': ' '.join(points),
        'pv_max': pv_max, 'uv_max': uv_max,
    }


@app.route('/admin/dashboard')
@login_required
def dashboard():
    """后台首页：访问概况 + 内容资产 + 运行状态。"""
    site = current_app.config.get('HY_SITE_KEY', 'hmb')
    today = date.today()
    # 表由 tools/logstats.py 首次运行时创建；未采集前不应让页面 500
    try:
        rows = (TrafficDaily.query
                .filter(TrafficDaily.site == site)
                .order_by(TrafficDaily.stat_date.desc())
                .limit(30).all())
    except OperationalError:
        db.session.rollback()
        rows = []
    by_date = {r.stat_date: r for r in rows}

    def pack(row):
        if row is None:
            return {'human': 0, 'uv': 0, 'page': 0, 'pv': 0, 's404': 0,
                    'scan': 0, 'rt': 0.0, 'bot': 0}
        return {'human': row.human_pv, 'uv': row.uv, 'page': row.page_pv,
                'pv': row.pv, 's404': row.s404, 'scan': row.scan_hits,
                'rt': row.avg_rt or 0.0, 'bot': row.bot_req}

    cur = by_date.get(today)
    yest = by_date.get(today - timedelta(days=1))
    today_stat = pack(cur)
    yest_stat = pack(yest) if yest else None

    def delta(now, before):
        if not before:
            return None
        return round((now - before) / before * 100, 1)

    trend = []
    for offset in range(6, -1, -1):
        d = today - timedelta(days=offset)
        s = pack(by_date.get(d))
        trend.append({'label': d.strftime('%m-%d'), 'human': s['human'], 'uv': s['uv']})
    peak = max([t['human'] for t in trend] + [1])

    def loads(text):
        try:
            return json.loads(text) if text else []
        except (ValueError, TypeError):
            return []

    stats = {
        'products': Product.query.count(),
        'categories': Category.query.count(),
        'photos': Photo.query.count(),
        'messages': Message.query.count(),
    }
    todo = {
        'no_photo': Product.query.filter(~Product.photos.any()).count(),
        'no_content': Product.query.filter(
            Product.content.is_(None) | (Product.content == '')).count(),
        'zero_click': Product.query.filter(
            Product.clicks.is_(None) | (Product.clicks == 0)).count(),
    }
    day_start = datetime.combine(today, datetime.min.time())

    return render_template(
        'dashboard.html',
        today_stat=today_stat,
        yest_stat=yest_stat,
        d_human=delta(today_stat['human'], yest_stat['human']) if yest_stat else None,
        d_uv=delta(today_stat['uv'], yest_stat['uv']) if yest_stat else None,
        today_messages=Message.query.filter(Message.timestamp >= day_start).count(),
        trend=trend,
        chart=_build_trend_chart(trend),
        trend_peak=peak,
        top_paths=loads(cur.top_paths if cur else None),
        top_refs=loads(cur.top_refs if cur else None),
        top_products=(Product.query
                      .filter(Product.clicks.isnot(None))
                      .order_by(Product.clicks.desc())
                      .limit(5).all()),
        recent_messages=Message.query.order_by(Message.timestamp.desc()).limit(5).all(),
        stats=stats,
        todo=todo,
        system=_system_snapshot(),
        traffic_updated=cur.updated_at if cur else None,
        has_traffic=cur is not None,
    )


PENDING_META = {
    'no_photo': {
        'title': '产品缺少图片',
        'desc': '以下产品尚未上传任何图片，前台会显示默认占位图。',
    },
    'no_content': {
        'title': '产品缺少描述',
        'desc': '以下产品的详细描述为空，建议补充产品参数与工艺说明。',
    },
    'zero_click': {
        'title': '从未被点击',
        'desc': '以下产品的点击量为 0 或尚未记录，可检查标题、图片与分类曝光。',
    },
}


@app.route('/admin/dashboard/pending/<kind>')
@login_required
def pending(kind):
    """待处理明细：按类别列出具体产品，供后台逐个编辑。"""
    meta = PENDING_META.get(kind)
    if meta is None:
        abort(404)
    if kind == 'no_photo':
        query = Product.query.filter(~Product.photos.any())
    elif kind == 'no_content':
        query = Product.query.filter(
            Product.content.is_(None) | (Product.content == ''))
    else:
        query = Product.query.filter(
            Product.clicks.is_(None) | (Product.clicks == 0))
    products = query.order_by(Product.id.desc()).all()
    return render_template('pending.html', meta=meta, kind=kind,
                           products=products, total=len(products))


@app.route('/admin/message', methods=['GET'])
@login_required
def message():
    page = request.args.get('page', 1, type=int)
    pagination = Message.query.order_by(Message.timestamp.desc()).paginate(page=page, per_page=current_app.config[
        'HY_MESSAGE_PER_PAGE'])
    messages = pagination.items
    return render_template('message.html', messages=messages, pagination=pagination)


@app.route('/delete_message/<int:message_id>', methods=['POST'])
@login_required
def delete_message(message_id):
    message = db.get_or_404(Message, message_id)
    db.session.delete(message)
    db.session.commit()
    flash('删除成功.', 'success')
    return redirect(url_for('message'))


@app.route('/admin/change_password', methods=['GET', 'POST'])
@login_required
def change_password():
    form = ChangePasswordForm()
    if form.validate_on_submit():
        admin = db.session.get(Admin, current_user.id)
        if admin.validate_password(form.current_password.data):
            admin.set_password(form.new_password.data)
            db.session.commit()
            flash('密码修改成功,请重新登录.', 'success')
            logout_user()
            return redirect(url_for('login'))
        else:
            flash('原密码错误.', 'warning')
    return render_template('change_password.html', form=form)


@app.route('/admin/add_category', methods=['GET', 'POST'])
@login_required
def add_category():
    form = AddCategoryForm()
    categories = Category.query.all()
    if form.validate_on_submit():
        existing_category = Category.query.filter_by(name=form.name.data).first()
        if existing_category:
            flash('分类已存在.', 'warning')
            return redirect(url_for('add_category'))
        else:
            category = Category(name=form.name.data, description=form.description.data)
            db.session.add(category)
            db.session.commit()
            flash('添加成功.', 'success')
            return redirect(url_for('admin'))
    return render_template('add_category.html', form=form, categories=categories)


# 编辑分类
@app.route('/edit_category/<int:category_id>', methods=['GET', 'POST'])
@login_required
def edit_category(category_id):
    category = Category.query.get(category_id)
    form = EditCategoryForm()
    if form.validate_on_submit():
        category.name = form.name.data
        category.description = form.description.data
        db.session.commit()
        flash('修改成功.', 'success')
        return redirect(url_for('admin'))
    form.name.data = category.name
    form.description.data = category.description
    return render_template('edit_category.html', form=form)


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5001, debug=True)


@app.cli.command()  # 生成数据
def forge():
    from fakes import fake_categories, fake_products, fake_about, fake_advantage, fake_website_info
    click.echo('Drop tables....')
    db.drop_all()
    click.echo('Delete uploads photo...')
    if os.path.exists(current_app.config['HY_UPLOAD_PATH']):
        shutil.rmtree(current_app.config['HY_UPLOAD_PATH'])
        os.mkdir(current_app.config['HY_UPLOAD_PATH'])
    click.echo('Initialized database......')
    db.create_all()
    click.echo('Generating categories...')
    fake_categories()
    click.echo('Generating products...')
    fake_products()
    click.echo('Generating about_us text...')
    fake_about()
    click.echo('Generating advantage text...')
    fake_advantage()
    click.echo('Generating website info...')
    fake_website_info()

    click.echo('Done.')


@app.cli.command()
@click.option('--username', prompt=True, help='The username used to login.')
@click.option('--password', prompt=True, hide_input=True, confirmation_prompt=True, help='The password used to login.')
def admin(username, password):
    """Create admin."""

    click.echo('Initializing the database...')
    db.create_all()
    admin = Admin.query.first()
    if admin:
        click.echo('The administrator already exists, updating...')
        admin.username = username
        admin.set_password(password)
    else:
        click.echo('Creating the temporary administrator account...')
        admin = Admin(
            username=username,
        )
        admin.set_password(password)
        db.session.add(admin)
        db.session.commit()

        click.echo('Done.')
