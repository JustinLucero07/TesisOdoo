import logging
import qrcode
import base64
from io import BytesIO
from odoo import models, fields, api
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class EstateProperty(models.Model):
    _name = 'estate.property'
    _description = 'Propiedad Inmobiliaria'
    _inherit = ['mail.thread', 'mail.activity.mixin', 'estate.whatsapp.mixin']
    _order = 'create_date desc'
    _rec_name = 'title'

    name = fields.Char(
        string='Referencia', readonly=True, copy=False,
        default='Nuevo')
    title = fields.Char(string='Título', required=True, tracking=True)
    description = fields.Html(string='Descripción')

    @api.depends('title', 'name')
    def _compute_display_name(self):
        for rec in self:
            rec.display_name = rec.title or rec.name or 'Nuevo'

    @api.model
    def _name_search(self, name='', domain=None, operator='ilike', limit=100, order=None):
        """Permite buscar por título o por referencia (PROP-0039)."""
        domain = domain or []
        if name:
            domain = ['|', ('title', operator, name), ('name', operator, name)] + domain
        return self._search(domain, limit=limit, order=order)
    property_type_id = fields.Many2one(
        'estate.property.type', string='Tipo de Propiedad',
        required=True, tracking=True, index=True)
    product_id = fields.Many2one(
        'product.template', string='Producto Vinculado', copy=False, readonly=True,
        help="Producto nativo de Odoo sincronizado para facturación")
    
    offer_type = fields.Selection([
        ('sale', 'Venta'),
        ('rent', 'Arrendamiento'),
    ], string='Tipo de Oferta', default='sale', tracking=True, index=True)

    # --- Ubicación ---
    street = fields.Char(string='Dirección')
    city = fields.Char(string='Ciudad', default='Cuenca', tracking=True, index=True)
    state_id = fields.Many2one(
        'res.country.state', string='Provincia/Estado',
        default=lambda self: self.env['res.country.state'].search(
            [('name', 'ilike', 'Azuay'), ('country_id.code', '=', 'EC')], limit=1))
    country_id = fields.Many2one(
        'res.country', string='País',
        default=lambda self: self.env['res.country'].search([('code', '=', 'EC')], limit=1))
    zip_code = fields.Char(string='Código Postal')
    sector = fields.Char(string='Sector / Barrio', tracking=True)
    street_number = fields.Char(string='Número de Casa/Edificio', tracking=True)
    cadastral_code = fields.Char(string='Clave Catastral', tracking=True)

    _EC_POSTAL_CODES = {
        'cuenca': '010101', 'guayaquil': '090101', 'quito': '170101',
        'loja': '110101', 'ambato': '180101', 'riobamba': '060101',
        'machala': '070101', 'portoviejo': '130101', 'manta': '130701',
        'esmeraldas': '080101', 'ibarra': '100101', 'santo domingo': '230101',
    }

    latitude = fields.Float(string='Latitud', digits=(10, 7))
    longitude = fields.Float(string='Longitud', digits=(10, 7))
    company_currency = fields.Many2one(
        'res.currency', string='Moneda', 
        default=lambda self: self.env.company.currency_id)
    map_url = fields.Char(string='URL del Mapa', compute='_compute_map_url')
    map_iframe = fields.Html(string='Vista de Mapa', compute='_compute_map_iframe', sanitize=False)

    # --- Características ---
    price = fields.Float(string='Precio', tracking=True)
    bottom_price = fields.Float(string='Precio Tope (Mínimo)', tracking=True, help='El precio mínimo que el propietario está dispuesto a aceptar en una negociación.')
    area = fields.Float(
        string='Área de construcción (m²)', tracking=True,
        help='Metros cuadrados construidos / cubiertos.')
    land_area = fields.Float(
        string='Área de terreno (m²)', tracking=True,
        help='Metros cuadrados del lote o terreno.')
    bedrooms = fields.Integer(string='Habitaciones', default=0, tracking=True)
    bathrooms = fields.Float(string='Baños', default=0.0, tracking=True)
    parking_spaces = fields.Integer(string='Parqueaderos', default=0, tracking=True)
    floor = fields.Integer(string='Piso/Planta')
    year_built = fields.Integer(string='Año de Construcción')
    
    # Etiquetas
    tag_ids = fields.Many2many(
        'estate.property.tag',
        'estate_property_tag_rel',
        'property_id', 'tag_id',
        string='Etiquetas')

    # Inteligencia Artificial
    ai_vision_description = fields.Text(string='Descripción IA Vision', readonly=True)

    # --- Mejora 14: Tour Virtual 360° ---
    tour_360_url = fields.Char(
        string='URL Tour 360°',
        help='URL de imagen equirectangular 360° o tour externo (Matterport, etc.). Se mostrará con Pannellum.js en el portal.')
    tour_360_active = fields.Boolean(
        string='Tour 360° Activo', default=False,
        help='Activa el visor 360° en el portal público.')

    # --- Mejora 13: Calculadora de Plusvalía ---
    roi_appreciation_rate = fields.Float(
        string='Apreciación Anual Estimada (%)', default=5.0,
        help='Porcentaje de plusvalía anual esperado. Promedio Ecuador: 5-8%.')
    roi_5year_value = fields.Float(
        string='Valor Estimado a 5 Años ($)', compute='_compute_roi', store=True)

    # --- AVM (Automated Valuation Model) ---
    avm_estimated_price = fields.Float(
        string='Valor M. Estimado (AVM)', readonly=True, tracking=True,
        help='Precio estimado por el Modelo Automático de Valoración (AVM) basado en ventas comparables en la misma ciudad y tipo de propiedad.')
    avm_last_calculated = fields.Datetime(
        string='Último AVM', readonly=True,
        help='Fecha y hora en que se calculó por última vez el valor estimado.')
    avm_status = fields.Selection([
        ('fair', 'Justo (Alineado al Mercado)'),
        ('high', 'Sobrevalorado'),
        ('low', 'Subestimado/Oportunidad'),
        ('insufficient', 'Datos Insuficientes')
    ], string='Estado AVM', compute='_compute_avm_status', store=True,
        help='Compara el precio de publicación con el valor estimado por el AVM. "Justo" = diferencia < 10%, "Sobrevalorado" = precio > AVM en más del 10%, "Subestimado" = precio < AVM en más del 10%.')
    # Mejora 6: AVM con comparables
    avm_comparable_count = fields.Integer(
        string='Comparables AVM', readonly=True,
        help='Número de propiedades similares usadas para calcular el AVM.')
    avm_confidence = fields.Selection([
        ('high', 'Alta (10+ comparables)'),
        ('medium', 'Media (3-9 comparables)'),
        ('low', 'Baja (1-2 comparables)'),
        ('none', 'Sin datos'),
    ], string='Confianza AVM', compute='_compute_avm_confidence', store=True)
    avm_price_trend = fields.Char(
        string='Tendencia de Precio', readonly=True,
        help='Tendencia del precio promedio en la zona en los últimos 6 meses.')

    # --- Predicción de Tiempo de Venta ---
    predicted_days_on_market = fields.Integer(
        string='Días Estimados en Mercado', compute='_compute_predicted_days', store=True,
        help='Basado en el promedio de propiedades similares vendidas en la misma ciudad y tipo.')

    # --- Property Score (0-100) ---
    property_score = fields.Integer(
        string='Puntuación de la Propiedad', compute='_compute_property_score', store=True,
        help='Puntuación de 0 a 100 que evalúa la calidad del expediente. Factores: precio alineado al mercado (+30), imágenes cargadas (+20), descripción completa (+10), precio mínimo definido (+10), propiedad visitada (+15), días en mercado razonables (+15). Mayor puntaje = más atractiva para compradores.')
    property_score_label = fields.Char(
        string='Nivel de Puntuación', compute='_compute_property_score', store=True,
        help='Clasificación del puntaje: Excelente (80+), Buena (60-79), Regular (40-59), Débil (<40).')

    # --- Fase 1: Captación y Exclusividad ---
    capture_sheet = fields.Binary(
        string='Hoja de Captación', attachment=True,
        help='Documento escaneado o PDF de la hoja de captación original.')
    capture_sheet_filename = fields.Char(string='Nombre del Archivo de Captación')
    capture_is_pdf = fields.Boolean(compute='_compute_capture_is_pdf')

    @api.depends('capture_sheet_filename')
    def _compute_capture_is_pdf(self):
        for rec in self:
            rec.capture_is_pdf = bool(rec.capture_sheet_filename and rec.capture_sheet_filename.lower().endswith('.pdf'))
    is_exclusive = fields.Boolean(
        string='En Exclusividad', default=False, tracking=True,
        help='Indica si la propiedad fue captada bajo contrato de exclusividad.')
    exclusive_user_id = fields.Many2one(
        'res.users', string='Asesor Responsable (Captador)', tracking=True,
        help='El asesor que captó esta propiedad, es decir quien consiguió que el '
             'propietario la pusiera con nosotros.')
    co_capture_user_id = fields.Many2one(
        'res.users', string='Asesor Responsable (Co-Captador)', tracking=True,
        help='Segundo asesor que participó en la captación, si la hicieron entre dos.')
    has_sign = fields.Boolean(
        string='Letrero puesto', default=False, tracking=True,
        help='Marca si ya se colocó el letrero de "Se vende / Se arrienda" en la propiedad.')
    capture_user_ids = fields.Many2many(
        'res.users', 'estate_property_capture_user_rel', 'property_id', 'user_id',
        string='Captadores', compute='_compute_capture_user_ids', store=True,
        help='Captador y co-captador juntos, para poder buscar "propiedades captadas '
             'por X" sin confundirlos con el asesor responsable de la venta.')

    @api.depends('exclusive_user_id', 'co_capture_user_id')
    def _compute_capture_user_ids(self):
        for rec in self:
            rec.capture_user_ids = (rec.exclusive_user_id | rec.co_capture_user_id)
    is_no_contract = fields.Boolean(
        string='Sin Contrato', default=False, tracking=True,
        help='Indica que la propiedad se gestiona sin un contrato formal firmado.')

    @api.onchange('is_no_contract')
    def _onchange_is_no_contract(self):
        if self.is_no_contract and self.is_exclusive:
            self.is_exclusive = False

    @api.onchange('is_exclusive')
    def _onchange_is_exclusive(self):
        if self.is_exclusive and self.is_no_contract:
            self.is_no_contract = False

    # --- Terreno / Solar ---
    is_land_type = fields.Boolean(
        string='Es Tipo Terreno',
        compute='_compute_is_land_type',
        store=False,
    )
    has_iprus = fields.Boolean(
        string='Tiene IPRUS', default=False, tracking=True,
        help='Informe de Regulación Metropolitana (IPRUS) emitido por el municipio para este terreno.')
    iprus_number = fields.Char(
        string='N° IPRUS', tracking=True,
        help='Número o código del documento IPRUS.')


    @api.depends('property_type_id', 'property_type_id.name')
    def _compute_is_land_type(self):
        _LAND_KEYWORDS = ('terreno', 'solar', 'lote', 'parcela', 'predio', 'campo')
        for rec in self:
            name = (rec.property_type_id.name or '').lower()
            rec.is_land_type = any(k in name for k in _LAND_KEYWORDS)

    # --- Comisiones ---
    commission_percentage = fields.Float(string='Porcentaje Comisión (%)', default=5.0)
    commission_amount = fields.Float(
        string='Monto Comisión', compute='_compute_commission_amount',
        inverse='_inverse_commission_amount', store=True, readonly=False,
        help='Puedes escribir el monto directamente: el porcentaje se recalcula solo. '
             'Y si cambias el porcentaje, el monto se recalcula a partir de este.')

    # --- Estado ---
    state = fields.Selection([
        ('draft', 'Borrador'),
        ('available', 'Disponible'),
        ('reserved', 'Reservado'),
        ('sold', 'Vendido'),
        ('rented', 'Arrendado'),
        ('cancelled', 'Retirada del Mercado'),
    ], string='Estado', default='draft', tracking=True, required=True, index=True)

    active = fields.Boolean(string='Activo', default=True)

    # --- Métricas de Venta ---
    date_listed = fields.Date(string='Fecha de Publicación', tracking=True,
        help='Fecha en que la propiedad se puso en el mercado.')
    date_sold = fields.Date(string='Fecha de Venta', tracking=True,
        help='Fecha en que se cerró la venta.')
    days_on_market = fields.Integer(
        string='Días en el Mercado', compute='_compute_days_on_market', store=True,
        help='Cantidad de días que la propiedad estuvo disponible antes de venderse.')
    sold_by = fields.Selection([
        ('agency', 'Agencia'),
        ('colleague', 'Colega'),
        ('referral', 'Pago a terceros / referido'),
        ('owner', 'Propietario'),
        ('external', 'Externo'),
    ], string='¿Quién Vendió?', tracking=True,
        help='Mismas opciones que "Cerrado por" en el asistente Vender Propiedad. '
             'Colega: otra persona o agencia vendió nuestra propiedad y la comisión se '
             'reparte como con un aliado. Pago a terceros / referido: se le paga un monto '
             'fijo a alguien y la comisión se calcula sobre el precio menos ese monto.')
    deal_partner_id = fields.Many2one(
        'res.partner', string='Colega / Referido', tracking=True,
        help='Quién vendió con nosotros (colega) o a quién se le paga por referir.')
    deal_partner_amount = fields.Float(
        string='Monto al referido ($)', tracking=True,
        help='Lo que se le paga al tercero o referido. Se resta del precio antes de '
             'calcular la comisión (ej. 140.000 − 1.000 = 139.000 × 3%).')

    # --- Arriendo ---
    date_rented = fields.Date(string='Fecha de Arrendamiento', tracking=True)
    tenant_id = fields.Many2one('res.partner', string='Arrendatario', tracking=True)
    rental_price = fields.Float(string='Valor del arriendo mensual ($)', tracking=True,
        help='Lo que paga el inquilino cada mes. La comisión se cobra solo sobre el primer mes.')
    rent_months = fields.Integer(string='Duración del contrato (meses)', tracking=True)
    rent_deposit = fields.Float(string='Garantía / depósito ($)', tracking=True,
        help='Dinero que deja el inquilino como garantía al empezar el arriendo.')
    rent_observations = fields.Text(string='Observaciones del arriendo')
    rented_by = fields.Selection([
        ('agency', 'Agencia'),
        ('colleague', 'Colega'),
        ('referral', 'Pago a terceros / referido'),
        ('owner', 'Propietario'),
        ('external', 'Externo'),
    ], string='Arrendado por', tracking=True,
        help='Mismas opciones que "Cerrado por" en una venta. Propietario y Externo no '
             'generan comisión; Colega reparte como con un aliado; con Referido la '
             'comisión se calcula sobre el arriendo menos lo del referido.')

    # --- Contratos ---
    contract_end_date = fields.Date(string='Vencimiento de Contrato', tracking=True,
        help='Fecha en que vence el contrato de exclusividad.')
    contract_reminder_days = fields.Integer(
        string='Días para Recordatorio', default=30,
        help='Cuántos días antes del vencimiento se generará una alerta.')

    @api.depends('date_listed', 'date_sold')
    def _compute_days_on_market(self):
        for rec in self:
            if rec.date_listed and rec.date_sold:
                rec.days_on_market = (rec.date_sold - rec.date_listed).days
            elif rec.date_listed:
                rec.days_on_market = (fields.Date.today() - rec.date_listed).days
            else:
                rec.days_on_market = 0

    # --- Imágenes ---
    image_ids = fields.One2many(
        'estate.property.image', 'property_id', string='Imágenes')
    video_ids = fields.One2many(
        'estate.property.video', 'property_id', string='Videos')
    gallery_ids = fields.Many2many(
        'ir.attachment', string='Fotos y videos',
        help='Arrastra fotos y videos aquí para subirlos directamente.')
    image_main = fields.Binary(string='Imagen Principal')

    # --- WordPress ---
    wp_post_id = fields.Integer(
        string='WordPress Post ID', readonly=True, index='btree_not_null')
    wp_published = fields.Boolean(string='Publicado en WordPress', default=False)
    wp_link = fields.Char(
        string='Enlace en la web', readonly=True, copy=False,
        help='Dirección de la propiedad en la página web. Al compartirla por '
             'WhatsApp se ve con la foto principal y el título.')
    wp_post_id_backup = fields.Integer(
        string='WordPress Post ID (Backup)', readonly=True,
        help='Almacena el Post ID original al desvincular, permitiendo re-enlazar sin perder la referencia.')
    wp_unlinked = fields.Boolean(
        string='Desvinculado de WordPress', default=False,
        help='Indica que esta propiedad estaba enlazada a WordPress pero fue desvinculada. El Post ID original se conserva en el backup.')

    # --- Sectores relacionados (para CRM matching y búsqueda) ---
    sector_keywords = fields.Char(
        string='Sectores Relacionados',
        help='Sectores y barrios relacionados separados por coma. Ej: Paccha, El Valle, Ricaurte'
    )
    wp_publish_location = fields.Boolean(
        string='Publicar Ubicación en WP',
        default=True,
        help='Si está activo, la dirección exacta y el mapa se publican en WordPress. '
             'Desactívalo si el propietario no quiere revelar la dirección pública.'
    )

    # --- Relaciones y Ventas ---
    owner_id = fields.Many2one('res.partner', string='Propietario', tracking=True, index=True)
    proxy_id = fields.Many2one('res.partner', string='Apoderado', tracking=True,
                               help='Persona autorizada para actuar en nombre del propietario.')
    buyer_id = fields.Many2one('res.partner', string='Comprador', tracking=True, index=True)
    user_id = fields.Many2one('res.users', string='Asesor Responsable', default=lambda self: self.env.user, tracking=True, index=True)
    co_user_id = fields.Many2one('res.users', string='Co-Asesor', tracking=True,
                                 help='Segundo asesor que colabora en esta propiedad.')
    commission_split_pct = fields.Float(
        string='Split Co-Asesor (%)', default=50.0,
        help='Porcentaje de la comisión que corresponde al Co-Asesor (el resto es del Asesor Responsable).')
    is_allied_property = fields.Boolean(
        string='Inmueble de Aliado', tracking=True,
        help='Marca este inmueble como vinculado a una agencia aliada: ya sea inventario de esa '
             'agencia que ofreces a tus clientes, o captación propia cuya comisión se reparte con '
             'ese aliado. Al activarlo, indica la agencia y el porcentaje que nos corresponde.')
    allied_agency_id = fields.Many2one(
        'res.partner', string='Agencia Aliada',
        domain=[('is_allied_agency', '=', True)],
        help='Agencia aliada relacionada con este inmueble.')
    allied_split_pct = fields.Float(
        string='Nuestra Parte de Comisión (%)', default=50.0,
        help='Porcentaje de la comisión de la propiedad que corresponde a nuestra agencia (por defecto 50%, es decir, la mitad para nosotros y la mitad para el aliado).')


    # --- Negocio Cerrado (datos del cierre, capturados al vender) ---
    deal_deadline = fields.Date(
        string='Fecha Máxima de Cumplimiento',
        help='Fecha límite para completar la escritura / cierre definitivo.')
    deal_earnest_amount = fields.Float(
        string='Seña / Arras ($)',
        help='Monto entregado como reserva al cerrar el negocio.')
    deal_earnest_received_by_agency = fields.Boolean(string='Recibió Inmobiliaria')
    deal_earnest_received_by_owner = fields.Boolean(string='Recibió Dueño')
    deal_earnest_received_by_proxy = fields.Boolean(string='Recibió Apoderado')
    deal_earnest_payment_cash = fields.Boolean(string='Efectivo')
    deal_earnest_payment_transfer = fields.Boolean(string='Transferencia')
    deal_earnest_payment_deposit = fields.Boolean(string='Depósito')
    deal_earnest_payment_other_check = fields.Boolean(string='Otro')
    deal_earnest_payment_other = fields.Char(
        string='Detalles del Pago (Banco, Cheque, etc.)',
        help='Opcional: detalles del depósito o transferencia.')
    deal_payment_type = fields.Selection([
        ('cash', 'Contado'),
        ('mortgage', 'Hipotecario (BIESS/Banco)'),
        ('owner', 'Financiamiento del Vendedor'),
        ('mixed', 'Mixto'),
        ('other', 'Otro'),
    ], string='Forma de Pago', default='cash')
    deal_payment_details = fields.Text(
        string='Detalles del Negocio',
        help='Condiciones de pago, plazos, observaciones del acuerdo.')
    deal_credit_institution = fields.Char(string='Institución de Crédito')
    deal_credit_advisor = fields.Char(string='Asesor de Crédito')
    deal_credit_advisor_phone = fields.Char(string='Teléfono Asesor de Crédito')
    deal_observations = fields.Text(string='Observaciones del Negocio')
    deal_lead_origin = fields.Char(
        string='Origen del Lead',
        help='Fuente/canal del lead de CRM vinculado a esta venta (Facebook, Sitio Web, '
             'Referido, etc.), capturada al momento del cierre.')

    # --- Calculadora de Hipoteca ---
    mortgage_down_payment_pct = fields.Float(string='Entrada (%)', default=20.0,
                                             help='Porcentaje de entrada sobre el precio.')
    mortgage_rate = fields.Float(string='Tasa de Interés Anual (%)', default=9.5,
                                 help='Tasa referencial BIESS/banco. Promedio Ecuador: 9-11%.')
    mortgage_term_years = fields.Integer(string='Plazo (años)', default=20)
    mortgage_down_payment = fields.Float(string='Valor Entrada ($)', compute='_compute_mortgage', store=True)
    mortgage_loan_amount = fields.Float(string='Monto a Financiar ($)', compute='_compute_mortgage', store=True)
    mortgage_monthly_payment = fields.Float(string='Cuota Mensual Estimada ($)', compute='_compute_mortgage', store=True)

    # --- Historial de Precios ---
    price_history_ids = fields.One2many('estate.property.price.history', 'property_id', string='Historial de Precios')
    price_history_count = fields.Integer(string='Cambios de Precio', compute='_compute_price_history_count')

    # --- Ofertas ---
    offer_ids = fields.One2many('estate.property.offer', 'property_id', string='Ofertas')
    offer_count = fields.Integer(string='N° Ofertas', compute='_compute_offer_count')
    best_offer = fields.Float(string='Mejor Oferta', compute='_compute_best_offer', store=True)

    # --- Gastos ---
    expense_ids = fields.One2many('estate.property.expense', 'property_id', string='Gastos')
    expense_count = fields.Integer(string='N° Gastos', compute='_compute_expense_count')
    total_expenses = fields.Float(string='Total Gastos', compute='_compute_total_expenses', store=True)

    # --- Tasaciones ---
    appraisal_ids = fields.One2many('estate.appraisal', 'property_id', string='Tasaciones')
    appraisal_count = fields.Integer(string='N° Tasaciones', compute='_compute_appraisal_count')

    # --- Citas / Agenda ---
    meeting_count = fields.Integer(string='Citas', compute='_compute_meeting_count')
    commission_ids = fields.One2many('estate.commission', 'property_id', string='Historial de Comisiones')
    commission_count = fields.Integer(string='N° Comisiones', compute='_compute_commission_count')

    advisor_fb_post_ids = fields.One2many(
        'estate.advisor.fb.post', 'property_id', string='Posts Personales de Asesores')
    advisor_fb_post_count = fields.Integer(
        string='Posts FB', compute='_compute_advisor_fb_post_count')

    contract_ids = fields.One2many('estate.contract', 'property_id', string='Contratos')
    contract_count = fields.Integer(string='N° Contratos', compute='_compute_contract_count')

    bot_link_ids = fields.One2many('estate.property.bot.link', 'property_id', string='Links del Bot')

    @api.depends('contract_ids')
    def _compute_contract_count(self):
        for rec in self:
            rec.contract_count = len(rec.contract_ids)

    def action_open_contracts(self):
        self.ensure_one()
        return {
            'name': 'Contratos',
            'type': 'ir.actions.act_window',
            'res_model': 'estate.contract',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {'default_property_id': self.id},
        }

    def action_new_contract(self):
        """Acceso directo: abre el formulario de un contrato nuevo en blanco
        con la propiedad y sus datos derivados ya precargados.

        El tipo de contrato de captación se deduce solo, igual que "Sin
        Contrato": si hay Apoderado se usa la variante "(Apoderado)", si no
        la de "(Propietario)"; y "En Exclusividad" decide si es la variante
        con o sin exclusividad. No hace falta un check aparte de "Sin
        Exclusividad": que "En Exclusividad" esté apagado ya significa eso."""
        self.ensure_one()
        if self.is_no_contract:
            contract_type = 'no_contract'
        else:
            has_proxy = bool(self.proxy_id)
            if self.is_exclusive:
                contract_type = 'exclusive_proxy' if has_proxy else 'exclusive_owner'
            else:
                contract_type = 'non_exclusive_proxy' if has_proxy else 'non_exclusive_owner'
        ctx = {
            'default_property_id': self.id,
            'default_contract_type': contract_type,
        }
        if self.buyer_id:
            ctx['default_partner_id'] = self.buyer_id.id
        return {
            'name': 'Nuevo Contrato',
            'type': 'ir.actions.act_window',
            'res_model': 'estate.contract',
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'current',
            'context': ctx,
        }

    @api.depends('price', 'mortgage_down_payment_pct', 'mortgage_rate', 'mortgage_term_years')
    def _compute_mortgage(self):
        import math
        for rec in self:
            price = rec.price or 0.0
            down_pct = (rec.mortgage_down_payment_pct or 20.0) / 100.0
            annual_rate = (rec.mortgage_rate or 9.5) / 100.0
            years = rec.mortgage_term_years or 20
            down = price * down_pct
            loan = price - down
            rec.mortgage_down_payment = down
            rec.mortgage_loan_amount = loan
            if loan > 0 and annual_rate > 0 and years > 0:
                monthly_rate = annual_rate / 12
                n = years * 12
                rec.mortgage_monthly_payment = loan * (monthly_rate * (1 + monthly_rate) ** n) / ((1 + monthly_rate) ** n - 1)
            else:
                rec.mortgage_monthly_payment = 0.0

    def _compute_price_history_count(self):
        for rec in self:
            rec.price_history_count = len(rec.price_history_ids)

    @api.depends('offer_ids')
    def _compute_offer_count(self):
        for rec in self:
            rec.offer_count = len(rec.offer_ids)

    @api.depends('offer_ids.offer_amount', 'offer_ids.state')
    def _compute_best_offer(self):
        for rec in self:
            active_offers = rec.offer_ids.filtered(lambda o: o.state not in ('rejected', 'expired'))
            rec.best_offer = max(active_offers.mapped('offer_amount'), default=0.0)

    @api.depends('expense_ids')
    def _compute_expense_count(self):
        for rec in self:
            rec.expense_count = len(rec.expense_ids)

    @api.depends('expense_ids.amount', 'expense_ids.state')
    def _compute_total_expenses(self):
        for rec in self:
            paid = rec.expense_ids.filtered(lambda e: e.state == 'paid')
            rec.total_expenses = sum(paid.mapped('amount'))

    def _compute_appraisal_count(self):
        for rec in self:
            rec.appraisal_count = len(rec.appraisal_ids)

    def action_view_capture_sheet(self):
        """Abre la Hoja de Captación en una pestaña nueva a pantalla completa,
        usando el visor de PDF nativo del navegador (en vez de un widget
        embebido siempre visible en el formulario)."""
        self.ensure_one()
        if not self.capture_sheet:
            return False
        return {
            'type': 'ir.actions.act_url',
            'url': f'/web/content/estate.property/{self.id}/capture_sheet?download=false',
            'target': 'new',
        }

    def action_view_price_history(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Historial de Precios — {self.title}',
            'res_model': 'estate.property.price.history',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {'default_property_id': self.id},
        }

    def action_view_offers(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Ofertas — {self.title}',
            'res_model': 'estate.property.offer',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {'default_property_id': self.id},
        }

    def action_view_expenses(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Gastos — {self.title}',
            'res_model': 'estate.property.expense',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {'default_property_id': self.id},
        }

    @api.depends('commission_ids')
    def _compute_commission_count(self):
        for rec in self:
            rec.commission_count = len(rec.commission_ids)

    def _compute_estate_money_links(self):
        Payment = self.env['account.payment']
        for prop in self:
            prop.estate_link_sale_count = len(prop.sale_order_ids.filtered(lambda o: o.state != 'cancel'))
            prop.estate_link_payment_count = Payment.search_count([
                ('estate_property_id', '=', prop.id), ('estate_kind', '!=', False),
                ('state', '!=', 'canceled')]) if prop.id else 0

    def action_view_sale_orders(self):
        self.ensure_one()
        orders = self.sale_order_ids.filtered(lambda o: o.state != 'cancel')
        action = {'type': 'ir.actions.act_window', 'name': 'Venta', 'res_model': 'sale.order'}
        if len(orders) == 1:
            action.update(view_mode='form', res_id=orders.id)
        else:
            action.update(view_mode='list,form', domain=[('id', 'in', orders.ids)])
        return action

    def action_view_estate_payments(self):
        """Cobros al propietario y pagos a asesores de esta propiedad."""
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id(
            'estate_management.action_estate_payments_advisor')
        action.update(name='Cobros y pagos', domain=[
            ('estate_property_id', '=', self.id), ('estate_kind', '!=', False)],
            context={'search_default_not_canceled': 1})
        return action

    def action_view_commissions(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Comisiones — {self.title}',
            'res_model': 'estate.commission',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            # Agrupadas por rol y sin el total repartido, para que se lea quién
            # cobra qué en esta propiedad y no se mezcle con el total.
            'context': {
                'default_property_id': self.id,
                'search_default_only_children': 1,
                'search_default_group_role': 1,
            },
        }

    def action_download_all_images(self):
        """Descarga todas las fotos de la propiedad en un solo ZIP."""
        self.ensure_one()
        imagenes = self.image_ids.filtered('image')
        if not imagenes:
            raise UserError('Esta propiedad todavía no tiene fotos en la galería.')
        return imagenes._build_zip_download()

    def action_view_appraisals(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Tasaciones — {self.title}',
            'res_model': 'estate.appraisal',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {'default_property_id': self.id},
        }

    def _record_price_change(self, old_price, new_price, reason='market'):
        """Registra un cambio de precio en el historial."""
        if old_price != new_price:
            self.env['estate.property.price.history'].create({
                'property_id': self.id,
                'old_price': old_price,
                'new_price': new_price,
                'change_reason': reason,
            })

    def _compute_meeting_count(self):
        for rec in self:
            rec.meeting_count = self.env['calendar.event'].sudo().search_count([('property_id', '=', rec.id)])

    def _compute_advisor_fb_post_count(self):
        for rec in self:
            rec.advisor_fb_post_count = self.env['estate.advisor.fb.post'].search_count([('property_id', '=', rec.id)])

    def action_view_personal_posts(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Publicaciones personales — {self.title or self.name}',
            'res_model': 'estate.advisor.fb.post',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {
                'default_property_id': self.id,
                'default_user_id': self.env.user.id,
            },
        }

    def action_log_personal_post_fb(self):
        self.ensure_one()
        self.env['estate.advisor.fb.post'].create({
            'property_id': self.id,
            'user_id': self.env.user.id,
            'platform': 'facebook',
        })
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Publicación registrada',
                'message': f'Se registró tu publicación en Facebook para {self.title or self.name}.',
                'type': 'success',
                'sticky': False,
            },
        }

    def action_log_personal_post_ig(self):
        self.ensure_one()
        self.env['estate.advisor.fb.post'].create({
            'property_id': self.id,
            'user_id': self.env.user.id,
            'platform': 'instagram',
        })
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Publicación registrada',
                'message': f'Se registró tu publicación en Instagram para {self.title or self.name}.',
                'type': 'success',
                'sticky': False,
            },
        }

    def action_view_meetings(self):
        self.ensure_one()
        action = self.env.ref('calendar.action_calendar_event').read()[0]
        action['domain'] = [('property_id', '=', self.id)]
        action['context'] = {
            'default_property_id': self.id,
            'default_name': f"Cita para: {self.title}",
        }
        return action

    # --- Órdenes de Venta ---
    sale_order_ids = fields.One2many('sale.order', 'property_id', string='Órdenes de Venta')
    estate_link_sale_count = fields.Integer(compute='_compute_estate_money_links')
    estate_link_payment_count = fields.Integer(compute='_compute_estate_money_links')
    sale_count = fields.Integer(string='Ventas', compute='_compute_sale_count')

    def _compute_sale_count(self):
        for rec in self:
            rec.sale_count = self.env['sale.order'].sudo().search_count([('property_id', '=', rec.id)])

    def action_view_sale_orders(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Órdenes de Venta — {self.title}',
            'res_model': 'sale.order',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id)],
            'context': {
                'default_property_id': self.id,
                'default_estate_transaction_type': 'sale',
                'default_partner_id': (self.buyer_id.id if self.buyer_id else False) or (self.owner_id.id if self.owner_id else False),
            },
        }

    def action_create_sale_order(self):
        self.ensure_one()
        if self.state == 'sold':
            raise UserError(
                'Esta propiedad ya está vendida. No se puede crear otra orden de venta.')
        partner = self.buyer_id or self.owner_id
        if not partner:
            raise UserError('Asigna un Comprador o Propietario a la propiedad antes de crear la orden de venta.')
        # Buscar lead activo de CRM del mismo comprador para vincularlo
        active_lead = self.env['crm.lead'].search([
            ('partner_id', '=', partner.id),
            ('target_property_id', '=', self.id),
            ('type', '=', 'opportunity'),
            ('probability', '>', 0),
            ('probability', '<', 100),
        ], limit=1)
        if not active_lead:
            # Buscar por partner aunque no tenga la propiedad asignada
            active_lead = self.env['crm.lead'].search([
                ('partner_id', '=', partner.id),
                ('type', '=', 'opportunity'),
                ('probability', '>', 0),
                ('probability', '<', 100),
            ], limit=1)
        order_vals = {
            'partner_id': partner.id,
            'property_id': self.id,
            'estate_transaction_type': 'sale',
            'lead_id': active_lead.id if active_lead else False,
        }
        if self.product_id:
            order_vals['order_line'] = [(0, 0, {
                'product_id': self.product_id.id,
                'name': self.title,
                'price_unit': self.price,
                'product_uom_qty': 1,
            })]
        order = self.env['sale.order'].create(order_vals)
        self.message_post(body=f'Orden de venta <b>{order.name}</b> creada desde esta propiedad.')
        if active_lead:
            active_lead.message_post(
                body=f'Orden de venta <b>{order.name}</b> creada para la propiedad '
                     f'<b>{self.title}</b> por ${self.price:,.2f}.')
        return {
            'type': 'ir.actions.act_window',
            'name': 'Orden de Venta',
            'res_model': 'sale.order',
            'view_mode': 'form',
            'res_id': order.id,
        }

    # --- Facturas vinculadas ---
    invoice_ids = fields.One2many('account.move', 'property_id', string='Facturas Emitidas')
    property_invoice_count = fields.Integer(string='Nº Facturas', compute='_compute_property_invoice_count')

    def _compute_property_invoice_count(self):
        for rec in self:
            rec.property_invoice_count = self.env['account.move'].sudo().search_count([
                ('property_id', '=', rec.id),
                ('move_type', '=', 'out_invoice'),
            ])

    def action_view_property_invoices(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': f'Facturas — {self.title}',
            'res_model': 'account.move',
            'view_mode': 'list,form',
            'domain': [('property_id', '=', self.id), ('move_type', '=', 'out_invoice')],
            'context': {
                'default_property_id': self.id,
                'default_move_type': 'out_invoice',
            },
        }
    # --- Código QR ---
    qr_image = fields.Binary(string='Código QR', compute='_compute_qr_image', store=True)

    @api.depends('title', 'price', 'map_url')
    def _compute_qr_image(self):
        for rec in self:
            if rec.title:
                qr_data = f"Propiedad: {rec.title}\nPrecio: ${rec.price:,.2f}\nUbicación: {rec.map_url or 'Consultar'}"
                qr = qrcode.QRCode(version=1, box_size=5, border=4)
                qr.add_data(qr_data)
                qr.make(fit=True)
                img = qr.make_image(fill_color="black", back_color="white")
                temp = BytesIO()
                img.save(temp, format="PNG")
                rec.qr_image = base64.b64encode(temp.getvalue())
            else:
                rec.qr_image = False

    @api.depends('price', 'commission_percentage')
    def _compute_commission_amount(self):
        for rec in self:
            rec.commission_amount = (rec.price or 0.0) * (rec.commission_percentage / 100.0)

    def _inverse_commission_amount(self):
        for rec in self:
            if rec.price:
                rec.commission_percentage = (rec.commission_amount / rec.price) * 100.0

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'Nuevo') == 'Nuevo':
                vals['name'] = self.env['ir.sequence'].next_by_code('estate.property') or 'Nuevo'

        properties = super().create(vals_list)

        # Sincronizar automáticamente con un producto nativo de Odoo
        for prop in properties:
            if not prop.product_id:
                product_vals = {
                    'name': f"Inmueble: {prop.title}",
                    'type': 'service',  # Servicio para no requerir control de inventario
                    'list_price': prop.price,
                    'default_code': prop.name,
                }
                product = self.env['product.template'].sudo().create(product_vals)
                prop.product_id = product.id
            # Precio inicial en historial
            if prop.price:
                self.env['estate.property.price.history'].create({
                    'property_id': prop.id,
                    'old_price': 0,
                    'new_price': prop.price,
                    'change_reason': 'initial',
                })
            # Auto-etiquetado de contactos
            if prop.owner_id:
                prop.owner_id._apply_estate_category('estate_management.partner_category_owner')
                if not prop.owner_id.is_property_owner:
                    prop.owner_id.sudo().write({'is_property_owner': True})
            if prop.buyer_id:
                prop.buyer_id._apply_estate_category('estate_management.partner_category_buyer')
            # Auto-publicar en WordPress si se creó con wp_published=True
            if prop.wp_published and hasattr(prop, '_trigger_wp_sync_async'):
                prop._trigger_wp_sync_async()
            # Auto-geocodificar si hay dirección pero sin coordenadas
            if prop.street and prop.city and not prop.latitude:
                try:
                    prop._auto_geocode_silent()
                except Exception:
                    _logger.debug("Excepcion ignorada (best-effort)", exc_info=True)
            # Auto-completar código postal
            if not prop.zip_code and prop.city:
                code = self._EC_POSTAL_CODES.get(prop.city.lower().strip(), '')
                if code:
                    super(EstateProperty, prop).write({'zip_code': code})

        # Convertir imágenes subidas en lote (gallery_ids) a image_ids
        properties._sync_gallery_to_images()

        return properties

    def _sync_gallery_to_images(self):
        """Convierte los adjuntos subidos de golpe en la zona de carga rápida
        (gallery_ids, widget many2many_binary) en registros estate.property.image.

        image_ids es la fuente canónica que usan WordPress, la IA y los reportes;
        gallery_ids es solo una zona de carga múltiple intuitiva. Tras convertir,
        se limpia la zona y se eliminan los adjuntos temporales."""
        Image = self.env['estate.property.image']
        Video = self.env['estate.property.video']
        for prop in self:
            if not prop.gallery_ids:
                continue
            # Los videos se separan antes de leer `datas`: leerlo cargaría el
            # archivo entero en memoria solo para descartarlo.
            videos = prop.gallery_ids.filtered(
                lambda a: (a.mimetype or '').startswith('video/'))
            imagenes = prop.gallery_ids - videos

            base = Image.search_count([('property_id', '=', prop.id)])
            new_imgs = []
            for idx, att in enumerate(imagenes, 1):
                if not att.datas:
                    continue
                clean_name = (att.name or f'Imagen {base + idx}').rsplit('.', 1)[0]
                new_imgs.append({
                    'property_id': prop.id,
                    'image': att.datas,
                    'name': clean_name,
                    'sequence': (base + idx) * 10,
                })
            if new_imgs:
                Image.create(new_imgs)

            # Cada video reaprovecha su adjunto: se le cambia el dueño a su
            # registro de video en vez de copiarlo, así no se duplica en disco.
            base_v = Video.search_count([('property_id', '=', prop.id)])
            for idx, att in enumerate(videos, 1):
                video = Video.create({
                    'property_id': prop.id,
                    'name': (att.name or f'Video {base_v + idx}').rsplit('.', 1)[0],
                    'sequence': (base_v + idx) * 10,
                    'attachment_id': att.id,
                })
                att.sudo().write({
                    'res_model': 'estate.property.video',
                    'res_id': video.id,
                    'res_field': False,
                })

            # Limpiar zona de carga y borrar solo los adjuntos de fotos, que ya
            # se copiaron; los de video ahora son de su registro.
            prop.with_context(_syncing_gallery=True).gallery_ids = [(5, 0, 0)]
            imagenes.sudo().unlink()

    @api.constrains('year_built')
    def _check_year_built(self):
        import datetime
        current_year = datetime.date.today().year
        for rec in self:
            if rec.year_built and rec.year_built > current_year:
                raise UserError(f'El año de construcción ({rec.year_built}) no puede ser mayor al año actual ({current_year}).')
            if rec.year_built and rec.year_built < 1800:
                raise UserError(f'El año de construcción ({rec.year_built}) no es válido.')

    @api.constrains('bottom_price', 'price')
    def _check_bottom_price(self):
        for rec in self:
            if rec.bottom_price and rec.price and rec.bottom_price >= rec.price:
                raise UserError(
                    f'El precio mínimo aceptable (${rec.bottom_price:,.2f}) debe ser menor al precio de publicación (${rec.price:,.2f}).'
                )

    @api.constrains('commission_split_pct')
    def _check_commission_split(self):
        for rec in self:
            if not (0 <= rec.commission_split_pct <= 100):
                raise UserError('El porcentaje de split del Co-Asesor debe estar entre 0% y 100%.')

    # ── Onchange warnings (avisan al usuario antes del guardado) ──────────────
    @api.onchange('year_built')
    def _onchange_year_built_warn(self):
        import datetime
        current_year = datetime.date.today().year
        if self.year_built and (self.year_built > current_year or self.year_built < 1800):
            return {'warning': {
                'title': 'Año de construcción inválido',
                'message': f'El año {self.year_built} no será aceptado al guardar. '
                           f'Debe estar entre 1800 y {current_year}.',
            }}

    @api.onchange('bottom_price', 'price')
    def _onchange_bottom_price_warn(self):
        if self.bottom_price and self.price and self.bottom_price >= self.price:
            return {'warning': {
                'title': 'Precio mínimo inválido',
                'message': (
                    f'El precio mínimo aceptable (${self.bottom_price:,.2f}) debe ser '
                    f'MENOR al precio de publicación (${self.price:,.2f}). '
                    f'Ajuste el valor antes de guardar.'
                ),
            }}

    @api.onchange('commission_split_pct')
    def _onchange_commission_split_warn(self):
        if self.commission_split_pct and not (0 <= self.commission_split_pct <= 100):
            return {'warning': {
                'title': 'Comisión fuera de rango',
                'message': 'El % de split del Co-Asesor debe estar entre 0 y 100.',
            }}

    # Campos que, cuando cambian, deben re-sincronizar la propiedad en WordPress
    _WP_SYNC_FIELDS = {
        'title', 'description', 'price', 'area', 'land_area', 'bedrooms', 'bathrooms',
        'parking_spaces', 'street', 'city', 'state_id', 'country_id', 'zip_code',
        'latitude', 'longitude', 'property_type_id', 'state', 'image_main',
        'image_ids', 'year_built', 'wp_publish_location', 'sector_keywords',
    }

    def write(self, vals):
        # Capturar precios ANTES del write para el historial
        old_prices = {}
        if 'price' in vals:
            old_prices = {prop.id: prop.price for prop in self}

        res = super().write(vals)
        # Convertir imágenes subidas en lote (gallery_ids) a image_ids
        if 'gallery_ids' in vals and not self.env.context.get('_syncing_gallery'):
            self._sync_gallery_to_images()
        # Sincronizar actualizaciones hacia product.template
        for prop in self:
            if prop.product_id:
                product_vals = {}
                if 'title' in vals:
                    product_vals['name'] = f"Inmueble: {vals['title']}"
                if 'price' in vals:
                    product_vals['list_price'] = vals['price']
                if product_vals:
                    prop.product_id.sudo().write(product_vals)
        # Auto-sync a WordPress si la propiedad ya está publicada y cambia
        # algún campo relevante. Guard no_wp_sync para evitar bucles.
        # Se ejecuta en un hilo de fondo para no bloquear el guardado.
        if not self.env.context.get('no_wp_sync'):
            changed_wp_fields = self._WP_SYNC_FIELDS.intersection(vals.keys())
            if changed_wp_fields:
                for prop in self:
                    wp_pub = getattr(prop, 'wp_published', False)
                    wp_id = getattr(prop, 'wp_post_id', 0)
                    if wp_pub and wp_id and hasattr(prop, '_trigger_wp_sync_async'):
                        prop._trigger_wp_sync_async()
        # Historial de precios (usando precios capturados antes del write)
        if old_prices:
            new_price = vals['price']
            for prop in self:
                old_price = old_prices.get(prop.id, 0)
                if old_price and old_price != new_price:
                    reason = 'reduction' if new_price < old_price else 'increase'
                    prop._record_price_change(old_price, new_price, reason)

        # Auto-etiquetado cuando cambia propietario o comprador
        if 'owner_id' in vals:
            for prop in self:
                if prop.owner_id:
                    prop.owner_id._apply_estate_category('estate_management.partner_category_owner')
                    if not prop.owner_id.is_property_owner:
                        prop.owner_id.sudo().write({'is_property_owner': True})
        if 'buyer_id' in vals:
            for prop in self:
                if prop.buyer_id:
                    prop.buyer_id._apply_estate_category('estate_management.partner_category_buyer')
        # Auto-geocodificar cuando cambia la dirección (pero no cuando solo cambian coords)
        _ADDRESS_FIELDS = frozenset({'street', 'city', 'state_id', 'country_id'})
        _COORD_FIELDS = frozenset({'latitude', 'longitude'})
        if (not self.env.context.get('no_geocode')
                and _ADDRESS_FIELDS.intersection(vals)
                and not _COORD_FIELDS.intersection(vals)):
            for prop in self:
                if prop.street and prop.city:
                    try:
                        prop._auto_geocode_silent()
                    except Exception:
                        _logger.debug("Excepcion ignorada (best-effort)", exc_info=True)
        return res

    def unlink(self):
        non_draft = self.filtered(lambda p: p.state not in ('draft',))
        # El asesor solo puede eliminar propiedades en Borrador. Gerencia,
        # Marketing y Administración pueden eliminar en cualquier estado.
        puede_todo = self.env.user.has_group('estate_management.estate_group_manager')
        if non_draft and not puede_todo:
            titles = ', '.join(non_draft.mapped('title') or non_draft.mapped('name'))
            raise UserError(
                f"Un asesor solo puede eliminar propiedades en Borrador. Estas ya están "
                f"publicadas o vendidas: {titles}.\n\nUsa 'Volver a Borrador' primero, "
                f"o pide a Gerencia/Administración que la elimine."
            )
        return super().unlink()

    def action_publish(self):
        """Borrador → Disponible: primera publicación al mercado."""
        for prop in self:
            if not prop.date_listed:
                prop.write({'date_listed': fields.Date.today()})
            prop.write({'state': 'available'})
            prop.message_post(
                body='Propiedad publicada en el mercado.',
                message_type='comment',
                subtype_xmlid='mail.mt_note',
            )

    def action_set_draft(self):
        """Volver a borrador (desde Disponible o Reservado o Retirada)."""
        for prop in self:
            prop.write({'state': 'draft'})
            prop.message_post(
                body='Propiedad guardada como borrador (retirada del mercado temporalmente).',
                message_type='comment',
                subtype_xmlid='mail.mt_note',
            )

    def action_withdraw(self):
        """Retira la propiedad del catálogo sin registrarla como venta."""
        for prop in self:
            if prop.state in ('sold', 'rented'):
                raise UserError('No se puede retirar una propiedad que ya fue vendida o arrendada. Usa "Anular Venta" si ocurrió un error.')
            if hasattr(prop, 'action_unpublish_wordpress') and (getattr(prop, 'wp_published', False) or getattr(prop, 'wp_post_id', False)):
                try:
                    prop.action_unpublish_wordpress()
                except Exception as e:
                    _logger.warning('Error despublicando de WP al retirar propiedad %s: %s', prop.id, e)
            prop.write({'state': 'cancelled'})
            prop.message_post(
                body='<b>Propiedad retirada del catálogo.</b> El propietario decidió no vender/arrendar o se canceló la publicación (sin registro de venta ni comisión).',
                message_type='comment',
                subtype_xmlid='mail.mt_note',
            )

    def action_set_available(self):
        for prop in self:
            active_contracts = self.env['estate.contract'].search_count([
                ('property_id', '=', prop.id),
                ('state', '=', 'active'),
            ])
            if active_contracts:
                raise UserError(
                    f'"{prop.title}" tiene {active_contracts} contrato(s) activo(s). '
                    f'Cancela o cierra los contratos antes de cambiar el estado a Disponible.'
                )
        self.write({'state': 'available'})

    def action_cancel_sale(self):
        """Anula una venta registrada por error: cancela el pago de la factura
        (si lo tiene), la factura, la orden de venta y la comisión asociada, y
        devuelve la propiedad a Disponible. Solo se detiene con un error si la
        comisión ya fue PAGADA AL ASESOR — ese dinero salió de la agencia y
        requiere una corrección contable manual, no un anulado automático."""
        self.ensure_one()
        if self.state != 'sold':
            raise UserError('Solo se puede anular la venta de una propiedad marcada como Vendida.')

        commissions = self.env['estate.commission'].search([('property_id', '=', self.id)])
        if any(c.state == 'paid' for c in commissions):
            raise UserError(
                'Esta venta tiene una comisión YA PAGADA al asesor. No se puede anular '
                'automáticamente: revierte el pago desde Contabilidad y ajusta la comisión '
                'manualmente antes de anular la venta.'
            )

        orders = self.sale_order_ids.filtered(lambda o: o.state != 'cancel')
        for order in orders:
            invoices = order.invoice_ids.filtered(lambda m: m.state != 'cancel')
            for inv in invoices:
                if inv.payment_state in ('paid', 'in_payment', 'partial'):
                    payments = inv._get_reconciled_payments()
                    payments.filtered(lambda p: p.state != 'canceled').action_cancel()
                if inv.state == 'posted':
                    inv.button_draft()
                inv.button_cancel()
            order.action_cancel()

        commissions.filtered(lambda c: c.state != 'cancelled').action_cancel()

        self.with_context(no_wp_sync=True).write({
            'state': 'available',
            'buyer_id': False,
            'proxy_id': False,
            'date_sold': False,
            'sold_by': False,
            'deal_deadline': False,
            'deal_earnest_amount': 0,
            'deal_payment_type': False,
            'deal_payment_details': False,
            'deal_credit_institution': False,
            'deal_credit_advisor': False,
            'deal_credit_advisor_phone': False,
            'deal_observations': False,
        })
        self.message_post(body=(
            '<b>Venta anulada.</b> Se cancelaron la orden de venta, la factura y la '
            'comisión asociadas. La propiedad vuelve a estar Disponible.'
        ))

    def action_relist(self):
        """Re-listar una propiedad ya vendida/arrendada para volver al mercado."""
        self.ensure_one()
        active_contracts = self.env['estate.contract'].search_count([
            ('property_id', '=', self.id),
            ('state', '=', 'active'),
        ])
        if active_contracts:
            raise UserError(
                'No puedes re-listar esta propiedad porque tiene contratos activos. '
                'Cancela o cierra los contratos primero.'
            )
        self.write({
            'state': 'available',
            'buyer_id': False,
            'date_sold': False,
            'sold_by': False,
            'tenant_id': False,
            'date_rented': False,
            'rent_months': 0,
            'rent_deposit': 0.0,
            'rent_observations': False,
            'rented_by': False,
            'deal_partner_id': False,
            'deal_partner_amount': 0.0,
        })
        self.message_post(
            body='Propiedad re-listada en el mercado. Datos de venta anteriores archivados.',
            message_type='comment',
            subtype_xmlid='mail.mt_note',
        )

    def action_set_reserved(self):
        for prop in self:
            if prop.state != 'available':
                raise UserError(
                    f'"{prop.title}" solo puede reservarse cuando está Disponible (estado actual: {dict(prop._fields["state"].selection)[prop.state]}).'
                )
        self.write({'state': 'reserved'})

    def action_open_sale_wizard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Vender Propiedad',
            'res_model': 'estate.sale.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_property_id': self.id,
                'default_buyer_id': self.buyer_id.id or False,
                'default_sale_price': self.price or 0.0,
                'default_commission_pct': self.commission_percentage or 5.0,
            },
        }

    def action_edit_deal(self):
        self.ensure_one()
        if self.state != 'sold':
            raise UserError('Solo se pueden editar los datos de cierre en propiedades vendidas.')
        # Se cargan TODOS los datos del cierre: lo que no se cargue aquí se
        # guardaría vacío al confirmar y borraría lo que ya estaba.
        Wizard = self.env['estate.sale.wizard'].with_context(edit_deal_mode=True)
        wizard = Wizard.create(Wizard._edit_values_from_property(self))
        return {
            'name': 'Modificar Datos del Negocio Cerrado',
            'type': 'ir.actions.act_window',
            'res_model': 'estate.sale.wizard',
            'view_mode': 'form',
            'res_id': wizard.id,
            'target': 'new',
            'context': {'edit_deal_mode': True},
        }

    def _estate_web_url(self):
        """Enlace de la propiedad en la web, o False si no está publicada."""
        self.ensure_one()
        if not (self.wp_published and self.wp_post_id):
            return False
        if self.wp_link:
            return self.wp_link
        base = (self.env['ir.config_parameter'].sudo().get_param('estate_wp.url') or '').rstrip('/')
        # WordPress redirige ?p=ID a la dirección real de la propiedad.
        return '%s/?p=%d' % (base, self.wp_post_id) if base else False

    def action_set_rented(self):
        """Arriendo directo (sin ventana): mismo cálculo que la ventana con los
        valores de la ficha. La usa el asistente de IA."""
        self.ensure_one()
        if self.state not in ('available', 'reserved'):
            raise UserError('Solo se puede arrendar una propiedad Disponible o Reservada.')
        return self._estate_do_rent()

    def action_open_rent_wizard(self):
        self.ensure_one()
        if self.state not in ('available', 'reserved'):
            raise UserError('Solo se puede arrendar una propiedad Disponible o Reservada.')
        return {
            'type': 'ir.actions.act_window',
            'name': 'Arrendar Propiedad',
            'res_model': 'estate.rent.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_property_id': self.id},
        }

    def action_edit_rent(self):
        self.ensure_one()
        if self.state != 'rented':
            raise UserError('Solo se puede modificar el arriendo de una propiedad Arrendada.')
        return {
            'type': 'ir.actions.act_window',
            'name': 'Modificar Arriendo',
            'res_model': 'estate.rent.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_property_id': self.id, 'default_is_edit_mode': True},
        }

    def action_print_rent(self):
        self.ensure_one()
        return self.env.ref('estate_management.action_report_estate_rent').report_action(self)

    def _estate_rent_advisor(self):
        """Asesor de la comisión: el responsable, o el captador, o quien registra."""
        self.ensure_one()
        return self.user_id or self.exclusive_user_id or self.env.user

    def _estate_rent_commission_base(self):
        """Valor mensual sobre el que se calcula la comisión (menos el referido)."""
        self.ensure_one()
        base = self.rental_price or 0.0
        if self.rented_by == 'referral':
            base = max(base - (self.deal_partner_amount or 0.0), 0.0)
        return base

    def _estate_do_rent(self):
        if not self.rental_price and self.price:
            # En las propiedades de arriendo el valor mensual suele estar en "Precio".
            self.rental_price = self.price
        if not self.rental_price:
            raise UserError('Ingresa el Valor del arriendo mensual (o el Precio) antes de continuar.')
        if not self.user_id:
            self.user_id = self._estate_rent_advisor()

        if (self.wp_published or self.wp_post_id) and hasattr(self, 'action_unpublish_wordpress'):
            try:
                self.action_unpublish_wordpress()
            except Exception as e:
                _logger.warning('WP unpublish al arrendar propiedad %s falló: %s', self.id, e)

        vals = {'state': 'rented', 'offer_type': 'rent'}
        if not self.date_rented:
            vals['date_rented'] = fields.Date.today()
        self.with_context(no_wp_sync=True).write(vals)

        # Comisión solo del PRIMER mes de arriendo
        if self.rented_by in ('owner', 'external'):
            # Lo arrendó el propietario o un externo: no hay comisión para la oficina.
            return True
        base = self._estate_rent_commission_base()
        first_month_commission = base * (self.commission_percentage / 100.0)
        self._create_commission_records('rent', first_month_commission, base, self.commission_percentage)
        return True

    def _get_iva_tax(self):
        """Busca el impuesto de venta IVA 15% por monto/tipo (no por ID fijo,
        que puede variar entre bases de datos/compañías)."""
        return self.env['account.tax'].search([
            ('type_tax_use', '=', 'sale'), ('amount_type', '=', 'percent'),
            ('amount', '=', 15.0), ('company_id', '=', self.env.company.id),
        ], limit=1)

    def _process_native_sale(self, buyer, price, commission_amount, commission_pct, invoice_mode='commission', user_id=False, apply_vat=False, lead_id=False):
        """Crea y confirma la orden de venta nativa (sale.order) y genera +
        contabiliza la factura (account.move) según el modo de facturación elegido:
        - 'commission': Factura los Honorarios de Corretaje (al propietario si existe, o al cliente).
        - 'total': Factura el Valor Total del Inmueble (al comprador, para proyectos propios).
        - 'none': No genera facturación en Odoo.
        Devuelve (order, invoice).
        """
        self.ensure_one()
        if invoice_mode == 'none':
            return False, False

        order = invoice = False

        # Vincular lead de origen si se especificó o buscar la oportunidad relacionada
        active_lead = lead_id or self.env['crm.lead'].search([
            ('partner_id', '=', buyer.id),
            ('target_property_id', '=', self.id),
            ('type', '=', 'opportunity'),
        ], limit=1) or self.env['crm.lead'].search([
            ('partner_id', '=', buyer.id),
            ('type', '=', 'opportunity'),
        ], limit=1)

        if active_lead and hasattr(active_lead, 'lead_source_id') and active_lead.lead_source_id:
            self.write({'deal_lead_origin': active_lead.lead_source_id.name})

        try:
            # Si facturamos solo comisión (corretaje), el cliente por defecto es el dueño/propietario del inmueble si existe
            target_partner = self.owner_id.id if (invoice_mode == 'commission' and self.owner_id) else buyer.id
            order_vals = {
                'partner_id': target_partner,
                'property_id': self.id,
                'estate_transaction_type': 'sale',
                'lead_id': active_lead.id if active_lead else False,
            }
            if user_id:
                order_vals['user_id'] = user_id.id
            elif self.user_id:
                order_vals['user_id'] = self.user_id.id
            if self.product_id:
                if invoice_mode == 'commission':
                    line_name = f"Honorarios de Corretaje por Venta ({commission_pct}%) — {self.title}"
                    line_price = commission_amount
                else:
                    line_name = f"Venta de Inmueble — {self.title}"
                    line_price = price

                line_vals = {
                    'product_id': self.product_id.product_variant_id.id,
                    'name': line_name,
                    'price_unit': line_price,
                    'product_uom_qty': 1,
                }
                if apply_vat:
                    iva = self._get_iva_tax()
                    if iva:
                        line_vals['tax_ids'] = [(6, 0, [iva.id])]
                order_vals['order_line'] = [(0, 0, line_vals)]
            order = self.env['sale.order'].create(order_vals)
            order.action_confirm()

            # Forzar entregado = pedido para que sea facturable con cualquier política
            for line in order.order_line:
                if not line.display_type:
                    line.qty_delivered = line.product_uom_qty

            # Generar y contabilizar la factura desde la orden
            if order.order_line:
                invoices = order._create_invoices()
                if invoices:
                    invoices.action_post()
                    invoice = invoices[:1]
                    if user_id:
                        invoice.write({'invoice_user_id': user_id.id})
                    elif self.user_id:
                        invoice.write({'invoice_user_id': self.user_id.id})

                    # La factura queda por cobrar aunque el comprador pague de
                    # contado: "Contado" es cómo paga el comprador, no si el
                    # propietario ya pagó la comisión. El cobro se registra después
                    # (pago en la factura o "Marcar cobrada").
        except Exception as e:
            _logger.error('Flujo nativo de venta falló para propiedad %s: %s', self.id, e)
            raise UserError(
                'No se pudo generar la orden/factura de la venta: %s\n\n'
                'La propiedad NO se marcó como vendida.' % str(e))

        return order, invoice

    def _create_commission_records(self, commission_type, total_amount, sale_price, pct, lead_id=False):
        """Crea la comisión del negocio. Con Co-Asesor se divide entre los dos
        asesores según el split; si no, una sola comisión con el reparto por
        pasos prellenado con los asesores que ya se conocen."""
        today = fields.Date.today()
        if not lead_id:
            active_lead = self.env['crm.lead'].search([
                ('target_property_id', '=', self.id),
                ('type', '=', 'opportunity'),
            ], limit=1)
            lead_id = active_lead.id if active_lead else False

        # Inmueble de aliado o vendido por un colega: nuestra agencia solo cobra
        # nuestra porción de la comisión total.
        closed_by = self.rented_by if commission_type == 'rent' else self.sold_by
        if self.is_allied_property or closed_by == 'colleague':
            allied_ratio = (self.allied_split_pct or 50.0) / 100.0
            total_amount = total_amount * allied_ratio
            pct = pct * allied_ratio

        if self.co_user_id and 0 < self.commission_split_pct < 100:
            co_ratio = self.commission_split_pct / 100.0
            co_amount = total_amount * co_ratio
            main_amount = total_amount * (1.0 - co_ratio)
            commissions = self.env['estate.commission'].create([{
                'property_id': self.id,
                'lead_id': lead_id,
                'user_id': self.user_id.id,
                'sale_amount': sale_price,
                'commission_pct': pct * (1.0 - co_ratio),
                'amount': main_amount,
                'type': commission_type,
                'date': today,
                'state': 'approved',
            }, {
                'property_id': self.id,
                'lead_id': lead_id,
                'user_id': self.co_user_id.id,
                'sale_amount': sale_price,
                'commission_pct': pct * co_ratio,
                'amount': co_amount,
                'type': commission_type,
                'date': today,
                'state': 'approved',
            }])
            self.message_post(
                body=f'Comisión de ${total_amount:,.2f} dividida: '
                     f'{self.user_id.name} ${main_amount:,.2f} ({100-self.commission_split_pct:.0f}%) / '
                     f'{self.co_user_id.name} ${co_amount:,.2f} ({self.commission_split_pct:.0f}%)',
                message_type='comment', subtype_xmlid='mail.mt_note',
            )
            return commissions

        commission = self.env['estate.commission'].create({
            'property_id': self.id,
            'lead_id': lead_id,
            'user_id': self.user_id.id,
            'sale_amount': sale_price,
            'commission_pct': pct,
            'amount': total_amount,
            'type': commission_type,
            'date': today,
            'state': 'approved',
        })
        if commission_type == 'sale':
            # El reparto queda listo con los asesores probables: solo se revisa.
            commission.action_generate_split()
        return commission

    def action_create_invoice(self):
        self.ensure_one()
        # Validación: no facturar dos veces una propiedad ya vendida
        if self.state == 'sold':
            raise UserError(
                'Esta propiedad ya está vendida. No se puede generar otra factura de venta '
                'para una propiedad vendida.')
        if self.state == 'rented':
            raise UserError('Esta propiedad está arrendada; no aplica factura de venta.')
        if not self.buyer_id:
            raise UserError('Para facturar la propiedad, debes asignarle un Comprador.')

        product = self.product_id.product_variant_id if self.product_id else False
        
        lines = [(0, 0, {
            'product_id': product.id if product else False,
            'name': f"Venta de Inmueble: {self.title}",
            'price_unit': self.price,
            'quantity': 1,
            # El inmueble se factura SIN IVA por defecto (sin el 15%).
            'tax_ids': [(6, 0, [])],
        })]
        
        # Agregar una línea descriptiva con la Comisión calculada para trazabilidad
        if self.commission_amount > 0 and self.user_id:
            lines.append((0, 0, {
                'display_type': 'line_note',
                'name': f"Comisión Calculada para Asesor ({self.user_id.name}): ${self.commission_amount:,.2f} ({self.commission_percentage}%)",
            }))
            
        # Crear la factura de venta (account.move)
        invoice_vals = {
            'move_type': 'out_invoice',
            'partner_id': self.buyer_id.id if self.buyer_id else (self.owner_id.id if self.owner_id else False),
            'invoice_origin': self.name,
            'invoice_line_ids': lines,
        }
        if self.user_id:
            invoice_vals['invoice_user_id'] = self.user_id.id

        move = self.env['account.move'].create(invoice_vals)
        if hasattr(self, 'deal_payment_type') and self.deal_payment_type == 'cash':
            try:
                move.action_post()
                if move.payment_state in ('not_paid', 'partial'):
                    payment_register = self.env['account.payment.register'].with_context(active_model='account.move', active_ids=move.ids).create({
                        'payment_date': fields.Date.today(),
                        'amount': move.amount_total,
                    })
                    payment_register._create_payments()
                    _logger.info("Factura directa %s pagada automáticamente al ser Contado", move.name)
            except Exception as e_pay:
                _logger.warning("No se pudo auto-registrar pago al contado en factura directa: %s", e_pay)

        # Despublicar de WordPress al concretar la venta
        if (self.wp_published or self.wp_post_id) and hasattr(self, 'action_unpublish_wordpress'):
            try:
                self.action_unpublish_wordpress()
            except Exception as e:
                _logger.warning('WP unpublish al facturar propiedad %s falló: %s', self.id, e)

        self.with_context(no_wp_sync=True).write({'state': 'sold'})

        # Retornar acción para abrir la vista de la Factura recién generada
        return {
            'name': 'Factura Generada',
            'type': 'ir.actions.act_window',
            'res_model': 'account.move',
            'view_mode': 'form',
            'res_id': move.id,
            'target': 'current',
        }

    # --- Cron: Recordatorio de Contratos ---
    def _send_contract_whatsapp_template(self, phone, prop_title, fecha_vencimiento, dias_restantes, destinatario):
        """Recordatorio de contrato con plantilla aprobada de Meta.
        Parámetros: {{1}} destinatario, {{2}} propiedad, {{3}} fecha, {{4}} días restantes."""
        ICP = self.env['ir.config_parameter'].sudo()
        template = ICP.get_param('estate_management.whatsapp_contract_template', 'recordatorio_contrato')
        lang = ICP.get_param('estate_management.whatsapp_contract_template_lang', 'es')
        ok, _motivo = self._wa_send_template(
            phone, template, [destinatario, prop_title, fecha_vencimiento, str(dias_restantes)],
            lang=lang)
        return ok

    @api.model
    def _cron_check_contract_expiry(self):
        """Revisa contratos próximos a vencer: crea actividades + envía WhatsApp."""
        today = fields.Date.today()
        properties = self.search([
            ('contract_end_date', '!=', False),
            ('state', 'in', ['available', 'reserved']),
            ('id', 'not in', self.env.context.get('estate_skip_contract_ids') or []),
        ])
        for prop in properties:
            days_left = (prop.contract_end_date - today).days
            fecha_str = prop.contract_end_date.strftime('%d/%m/%Y')

            if 0 < days_left <= prop.contract_reminder_days:
                existing = self.env['mail.activity'].search([
                    ('res_model', '=', 'estate.property'),
                    ('res_id', '=', prop.id),
                    ('summary', 'ilike', 'Contrato por vencer'),
                ], limit=1)
                if not existing:
                    # Actividad en Odoo
                    prop.activity_schedule(
                        'mail.mail_activity_data_todo',
                        date_deadline=prop.contract_end_date,
                        summary=f'Contrato por vencer ({days_left} días)',
                        note=f'El contrato de la propiedad "{prop.title}" vence el {fecha_str}. Quedan {days_left} días.',
                        user_id=prop.user_id.id or self.env.uid,
                    )
                    # WhatsApp al asesor (plantilla Meta)
                    advisor = prop.user_id
                    if advisor and advisor.partner_id.mobile:
                        self._send_contract_whatsapp_template(
                            advisor.partner_id.mobile,
                            prop.title, fecha_str, days_left,
                            advisor.name,
                        )

            elif days_left <= 0:
                existing = self.env['mail.activity'].search([
                    ('res_model', '=', 'estate.property'),
                    ('res_id', '=', prop.id),
                    ('summary', 'ilike', 'VENCIDO'),
                ], limit=1)
                if not existing:
                    # Actividad en Odoo
                    prop.activity_schedule(
                        'mail.mail_activity_data_todo',
                        date_deadline=today,
                        summary='Contrato VENCIDO',
                        note=f'El contrato de la propiedad "{prop.title}" VENCIÓ el {fecha_str}.',
                        user_id=prop.user_id.id or self.env.uid,
                    )
                    # WhatsApp al asesor (plantilla Meta)
                    advisor = prop.user_id
                    if advisor and advisor.partner_id.mobile:
                        self._send_contract_whatsapp_template(
                            advisor.partner_id.mobile,
                            prop.title, fecha_str, 0,
                            advisor.name,
                        )

    @api.model
    def _cron_price_alerts(self):
        """Detecta propiedades sobrevaluadas con mucho tiempo en mercado y crea alertas."""
        today = fields.Date.today()
        props = self.search([
            ('state', '=', 'available'),
            ('avm_status', '=', 'high'),
            ('date_listed', '!=', False),
        ])
        for prop in props:
            dom = (today - prop.date_listed).days
            if dom >= 45:
                existing = self.env['mail.activity'].search([
                    ('res_model', '=', 'estate.property'),
                    ('res_id', '=', prop.id),
                    ('summary', 'ilike', 'reducir precio'),
                ], limit=1)
                if not existing:
                    prop.activity_schedule(
                        'mail.mail_activity_data_todo',
                        date_deadline=today,
                        summary=f'Considera reducir el precio ({dom} días sobrevaluado)',
                        note=(
                            f'La propiedad "{prop.title}" lleva {dom} días en el mercado '
                            f'y está SOBREVALORADA según el AVM '
                            f'(precio actual: ${prop.price:,.2f}, '
                            f'AVM estimado: ${prop.avm_estimated_price:,.2f}). '
                            f'Se recomienda revisar el precio de venta.'
                        ),
                        user_id=prop.user_id.id or self.env.uid,
                    )

    @api.depends('price', 'roi_appreciation_rate')
    def _compute_roi(self):
        """Mejora 13: Calcula plusvalía estimada a 5 años."""
        for rec in self:
            price = rec.price or 0.0
            appreciation = (rec.roi_appreciation_rate or 0.0) / 100.0
            if price > 0 and appreciation > 0:
                rec.roi_5year_value = price * ((1 + appreciation) ** 5)
            else:
                rec.roi_5year_value = price

    @api.model
    def _cron_stagnant_properties_alert(self):
        """Mejora 8: Alerta para propiedades sin visita en 45+ días."""
        from datetime import timedelta
        today = fields.Date.today()
        cutoff = today - timedelta(days=45)
        props = self.search([('state', '=', 'available'), ('date_listed', '<=', cutoff)])
        for prop in props:
            has_recent_visit = self.env['calendar.event'].sudo().search_count([
                ('property_id', '=', prop.id),
                ('visit_state', '=', 'done'),
                ('start', '>=', fields.Datetime.to_datetime(cutoff)),
            ])
            if not has_recent_visit:
                existing = self.env['mail.activity'].search([
                    ('res_model', '=', 'estate.property'),
                    ('res_id', '=', prop.id),
                    ('summary', 'ilike', 'Propiedad estancada'),
                ], limit=1)
                if not existing:
                    dom = (today - prop.date_listed).days if prop.date_listed else 0
                    prop.activity_schedule(
                        'mail.mail_activity_data_todo',
                        date_deadline=today,
                        summary=f'Propiedad estancada ({dom} días sin visitas)',
                        note=(
                            f'"{prop.title}" lleva {dom} días en el mercado sin visitas confirmadas. '
                            f'Acciones sugeridas: revisar precio, actualizar fotos o hacer campaña en redes.'
                        ),
                        user_id=prop.user_id.id or self.env.uid,
                    )

    def action_unpublish_wp(self):
        """Botón 'Despublicar de WP': elimina la propiedad de WordPress y marca
        wp_published = False en Odoo. Delega al método del módulo estate_wordpress
        (action_unpublish_wordpress) si está disponible; de lo contrario solo limpia
        los campos locales."""
        self.ensure_one()
        if hasattr(self, 'action_unpublish_wordpress'):
            return self.action_unpublish_wordpress()
        # Fallback: solo limpiar en Odoo
        self.write({'wp_published': False, 'wp_post_id': 0})
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Despublicado',
                'message': 'La propiedad fue marcada como no publicada en Odoo. '
                           'El módulo estate_wordpress no está instalado, verifica manualmente en WordPress.',
                'sticky': False,
                'type': 'warning',
            },
        }
