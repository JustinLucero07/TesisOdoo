import base64
import logging
import threading

from odoo import models, fields, api
from odoo.modules.registry import Registry
# Reemplazo con reintentos automáticos ante errores transitorios (timeout, 5xx, 429).
from odoo.addons.estate_management.tools.http_retry import requests_retry as requests

_logger = logging.getLogger(__name__)

# Campos cuyo cambio amerita re-publicar la propiedad en WordPress.
_WP_TRACKED_FIELDS = {
    'title', 'name', 'price', 'description', 'state', 'offer_type',
    'bedrooms', 'bathrooms', 'area', 'city', 'street',
    'property_type_id', 'latitude', 'longitude',
    # Asesor que aparece en la web (captador, o el responsable si no hay)
    'exclusive_user_id', 'user_id',
}

# =============================================================================
# MAPEO AUTOMÁTICO: Odoo → Houzez WordPress (inmobi.com.ec)
# =============================================================================

# property_type taxonomy: Odoo property_type_id.name → WordPress ID
HOUZEZ_TYPE_MAP = {
    'casa': 93,
    'casas': 93,
    'casa rentera': 126,
    'casa rentera / comercial': 126,
    'comercial': 126,
    'departamento': 95,
    'departamentos': 95,
    'suite': 95,
    'edificio': 96,
    'edificios': 96,
    'finca': 97,
    'quintas': 97,
    'finca / quinta': 97,
    'fincas / quintas': 97,
    'oficina': 98,
    'oficinas': 98,
    'local comercial': 98,
    'terreno': 94,
    'terrenos': 94,
    'lote': 94,
    'propiedad': 143,
}

# property_status taxonomy: Odoo state → WordPress ID
HOUZEZ_STATUS_MAP = {
    'available': 32,    # En Venta
    'reserved': 46,     # Nuevo Listado
    'sold': 123,        # Vendido
    'rented': 31,       # En Renta
}

# property_city taxonomy: Odoo city (texto libre) → WordPress ID
HOUZEZ_CITY_MAP = {
    'azogues': 137,
    'cañar': 106,
    'canar': 106,
    'cuenca': 102,
    'loja': 138,
    'paute': 130,
    'puerto inca': 142,
    'san fernando': 144,
    'san sebastian': 139,
    'santa isabel': 139,
    'san sebastian, santa isabel': 139,
    'sigsig': 127,
}

# property_feature taxonomy: texto → WordPress ID
HOUZEZ_FEATURE_MAP = {
    'aire acondicionado': 15,
    'amplio parqueadero': 103,
    'area social': 121,
    'área social': 121,
    'armarios empotrados': 116,
    'balcon': 117,
    'balcón': 117,
    'baño auxiliar': 109,
    'bano auxiliar': 109,
    'baño en habitacion principal': 110,
    'baño en habitación principal': 110,
    'barbacoa': 19,
    'buhardilla': 104,
    'cesped': 39,
    'césped': 39,
}


class EstatePropertyWordPress(models.Model):
    _inherit = 'estate.property'

    wp_needs_sync = fields.Boolean(
        string='Cambios pendientes para WordPress', default=False, copy=False,
        help='Se marca cuando una propiedad ya publicada cambia en campos relevantes. '
             'La tarea de re-sincronización la vuelve a publicar y limpia la marca.')

    wp_sync_state = fields.Selection([
        ('idle', 'No publicado'),
        ('syncing', 'Publicando...'),
        ('done', 'Publicado'),
        ('error', 'Error'),
    ], string='Estado Sincronización Web', default='idle', copy=False)

    def write(self, vals):
        res = super().write(vals)
        if self.env.context.get('no_wp_sync'):
            return res

        # 1. Si el estado cambia a no publicable (sold, rented, cancelled) o se archiva (active=False)
        new_state = vals.get('state')
        is_inactive = vals.get('active') is False
        if (new_state in ('sold', 'rented', 'cancelled')) or is_inactive:
            to_unpublish = self.filtered(lambda p: p.wp_published or p.wp_post_id)
            for prop in to_unpublish:
                try:
                    prop._wp_unpublish_now()
                except Exception as e:
                    _logger.warning("Auto-unpublish en write() falló para propiedad %s: %s", prop.id, e)

        # 2. Si cambian campos relevantes en propiedades publicadas que continúan en venta/reserva
        elif _WP_TRACKED_FIELDS.intersection(vals):
            published = self.filtered(
                lambda p: p.wp_published and not p.wp_needs_sync and p.state in ('available', 'reserved') and p.active
            )
            if published:
                published.with_context(no_wp_sync=True).write({'wp_needs_sync': True})
        return res

    def _wp_sync_now(self):
        """Sincroniza esta propiedad con WordPress de forma síncrona (uso en cron)."""
        self.ensure_one()
        cfg = self._get_wp_config()
        if cfg['active'] != 'True' or not cfg['url']:
            return False
        if not (self.latitude and self.longitude):
            self._auto_geocode_from_address()
        featured_id, gallery_ids = self._wp_upload_all_images(cfg)
        wp_id = self._wp_create_or_update_post(cfg, featured_id)
        if wp_id:
            meta = self._build_houzez_meta(cfg, featured_id, gallery_ids)
            self._wp_save_meta(cfg, wp_id, meta)
            self._wp_set_taxonomies(cfg, wp_id)
            self.with_context(no_wp_sync=True).write({
                'wp_post_id': wp_id, 'wp_published': True, 'wp_needs_sync': False})
            return True
        return False

    @api.model
    def _cron_wp_resync(self):
        """Re-publica en WordPress las propiedades con cambios pendientes."""
        ICP = self.env['ir.config_parameter'].sudo()
        if ICP.get_param('estate_wp.auto_resync', 'False') != 'True':
            return
        props = self.search([
            ('wp_published', '=', True),
            ('wp_needs_sync', '=', True),
            ('state', 'in', ('available', 'reserved')),
            ('active', '=', True),
        ], limit=20)
        for prop in props:
            try:
                prop._wp_sync_now()
                self.env.cr.commit()
            except Exception as e:
                self.env.cr.rollback()
                _logger.error("Cron re-sync WP falló para propiedad %s: %s", prop.id, e)
        if props:
            _logger.info("Cron re-sync WP: %d propiedad(es) procesadas.", len(props))

    @api.model
    def _cron_unpublish_sold_properties(self):
        """Verifica y despublica automáticamente de WordPress todas las propiedades
        que se encuentren vendidas, arrendadas, canceladas o archivadas pero sigan
        publicadas o con posts huérfanos en WordPress."""
        cfg = self._get_wp_config()
        if cfg['active'] != 'True' or not cfg['url']:
            # Sin conexión a WordPress no se puede borrar el post, pero la marca
            # local "Publicado" de una propiedad vendida o retirada ya no es cierta.
            stale = self.sudo().with_context(active_test=False).search([
                ('wp_published', '=', True),
                '|', ('state', 'in', ('sold', 'rented', 'cancelled')), ('active', '=', False),
            ])
            if stale:
                stale.with_context(no_wp_sync=True).write({'wp_published': False})
            return

        # 1. Propiedades con bandera activa en Odoo
        props_with_flag = self.sudo().with_context(active_test=False).search([
            '|',
            ('state', 'in', ('sold', 'rented', 'cancelled')),
            ('active', '=', False),
            '|',
            ('wp_published', '=', True),
            ('wp_post_id', '!=', 0),
        ])

        # 2. Propiedades vendidas o retiradas recientes para chequear que no haya quedado post huérfano en WP
        sold_props = self.sudo().with_context(active_test=False).search([
            ('state', 'in', ('sold', 'rented', 'cancelled')),
        ], limit=50)

        all_props = props_with_flag | sold_props
        if not all_props:
            return

        _logger.info("Cron WP Cleanup: Verificando %d propiedad(es) vendidas/no activas.", len(all_props))
        count = 0
        for prop in all_props:
            try:
                if prop.wp_published or prop.wp_post_id:
                    if prop._wp_unpublish_now():
                        count += 1
                else:
                    # Si no tiene bandera en Odoo, chequear si aún existe post huérfano en WP con este código
                    remote_ids = prop._wp_find_posts_by_reference(cfg)
                    if remote_ids:
                        _logger.info("Cron WP Cleanup: Encontrados posts huérfanos %s para propiedad %s (%s). Purgando...", remote_ids, prop.id, prop.name)
                        if prop._wp_unpublish_now():
                            count += 1
                self.env.cr.commit()
            except Exception as e:
                self.env.cr.rollback()
                _logger.error("Cron WP Cleanup: Error verificando propiedad %s: %s", prop.id, e)

        if count:
            _logger.info("Cron WP Cleanup completado: %d propiedad(es) purgadas de WordPress.", count)

    def _get_wp_config(self):
        """Get WordPress configuration."""
        ICP = self.env['ir.config_parameter'].sudo()
        method = ICP.get_param('estate_wp.auth_method', 'basic')
        user = ICP.get_param('estate_wp.username', '')
        pwd = ICP.get_param('estate_wp.app_password', '')
        token = ICP.get_param('estate_wp.jwt_token', '')

        auth = None
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.0.0 Safari/537.36 Odoo/19'
        }

        if method == 'jwt' and token:
            headers['Authorization'] = f'Bearer {token}'
        else:
            auth = (user, pwd)

        return {
            'url': ICP.get_param('estate_wp.url', '').rstrip('/'),
            'auth': auth,
            'headers': headers,
            'active': ICP.get_param('estate_wp.active', 'False'),
            'post_type': ICP.get_param('estate_wp.post_type', 'property'),
            'agent_id': ICP.get_param('estate_wp.agent_id', ''),
        }

    # -------------------------------------------------------------------------
    # AUTO-MAP TAXONOMIES
    # -------------------------------------------------------------------------
    def _get_houzez_type_ids(self):
        """Map Odoo property type name → Houzez property_type taxonomy IDs."""
        if not self.property_type_id:
            return []
        name = self.property_type_id.name.strip().lower()
        wp_id = HOUZEZ_TYPE_MAP.get(name)
        if wp_id:
            return [wp_id]
        # Partial match fallback
        for key, val in HOUZEZ_TYPE_MAP.items():
            if key in name or name in key:
                return [val]
        _logger.warning(f"No Houzez type mapping for: '{name}'. Using 'Propiedad' (143).")
        return [143]  # fallback: Propiedad

    def _get_houzez_status_ids(self):
        """Map Odoo state → Houzez property_status taxonomy IDs."""
        wp_id = HOUZEZ_STATUS_MAP.get(self.state, 32)
        return [wp_id]

    def _wp_get_or_create_term(self, cfg, taxonomy, name):
        """Devuelve el ID de un término de taxonomía en WordPress, creándolo si
        no existe. Se usa para el sector/barrio (property_area), que no tiene un
        mapa fijo de IDs como las ciudades."""
        name = (name or '').strip()
        if not name:
            return 0
        base = f"{cfg['url']}/wp-json/wp/v2/{taxonomy}"
        try:
            resp = requests.get(
                base, params={'search': name, 'per_page': 20},
                auth=cfg['auth'], headers=cfg['headers'], timeout=30)
            if resp.status_code == 200:
                for term in (resp.json() or []):
                    if (term.get('name') or '').strip().lower() == name.lower():
                        return term.get('id', 0)

            # No existe todavía → crearlo
            resp = requests.post(
                base, json={'name': name},
                auth=cfg['auth'], headers=cfg['headers'], timeout=30)
            if resp.status_code in (200, 201):
                return resp.json().get('id', 0)
            if resp.status_code == 400:
                # WP responde 'term_exists' con el ID del término que ya estaba
                existing = (resp.json().get('data') or {}).get('term_id')
                if existing:
                    return existing
            _logger.warning("WP taxonomía %s '%s' no resuelta (%s): %s",
                            taxonomy, name, resp.status_code, resp.text[:200])
        except Exception as e:
            _logger.warning("WP taxonomía %s '%s' error: %s", taxonomy, name, e)
        return 0

    def _get_houzez_area_ids(self, cfg):
        """Sector/barrio → taxonomía property_area de Houzez.

        Sin esto, la web solo mostraba la ciudad ("Cuenca, Azuay, Ecuador") y se
        perdía el sector ("Racar"): Houzez arma la línea de ubicación con las
        taxonomías, no con los campos meta de dirección."""
        if not getattr(self, 'wp_publish_location', True):
            return []
        raw = self.sector_keywords or self.street or ''
        ids = []
        for part in raw.split(','):
            term_id = self._wp_get_or_create_term(cfg, 'property_area', part)
            if term_id and term_id not in ids:
                ids.append(term_id)
        return ids

    def _get_houzez_city_ids(self):
        """Map Odoo city → Houzez property_city taxonomy IDs."""
        if not self.city:
            return []
        city = self.city.strip().lower()
        wp_id = HOUZEZ_CITY_MAP.get(city)
        if wp_id:
            return [wp_id]
        # Partial match fallback
        for key, val in HOUZEZ_CITY_MAP.items():
            if key in city or city in key:
                return [val]
        _logger.warning(f"No Houzez city mapping for: '{city}'")
        return []

    # -------------------------------------------------------------------------
    # AGENT SYNC
    # -------------------------------------------------------------------------
    def _wp_agent_user(self):
        """Asesor que aparece en la página web: el captador de la propiedad.
        Si no tiene captador, el asesor responsable."""
        self.ensure_one()
        return self.exclusive_user_id or self.user_id

    def _wp_find_agent_id(self, cfg, email):
        """Find Houzez Agent ID by email or name in WordPress using Search API."""
        if not email:
            return 0
        try:
            # Fallback 1: Buscar en CPT houzez_agent por email directamente (útil si el título o contenido incluyen el email)
            agent_url = f"{cfg['url']}/wp-json/wp/v2/search"
            params = {'type': 'post', 'subtype': 'houzez_agent', 'search': email, 'per_page': 1}
            resp = requests.get(agent_url, params=params, auth=cfg['auth'], headers=cfg['headers'], timeout=15)
            
            if resp.status_code == 200:
                results = resp.json()
                if results and isinstance(results, list):
                    agent_id = results[0].get('id', 0)
                    _logger.info(f"WP Agent found for {email}: ID {agent_id}")
                    return agent_id

            # Fallback 2: Buscar por nombre real del asesor en lugar del correo (las Plantillas a veces ocultan el correo al buscador)
            agent_name = self._wp_agent_user().name
            _logger.info(f"WP Agent not found by email. Try mapping exactly Name: '{agent_name}'")
            params = {'type': 'post', 'subtype': 'houzez_agent', 'search': agent_name, 'per_page': 10}
            resp = requests.get(agent_url, params=params, auth=cfg['auth'], headers=cfg['headers'], timeout=15)
            if resp.status_code == 200:
                results = resp.json()
                if results and isinstance(results, list):
                    for res in results:
                        if res.get('title', '').strip().lower() == agent_name.strip().lower():
                            agent_id = res.get('id', 0)
                            _logger.info(f"WP Agent found by Name match '{agent_name}': ID {agent_id}")
                            return agent_id

            _logger.warning(f"No WP Agent mapped automatically for '{email}' or '{agent_name}'.")
        except Exception as e:
            _logger.error(f"WP Agent Search Error: {e}")
        return 0

    # -------------------------------------------------------------------------
    # IMAGE UPLOAD
    # -------------------------------------------------------------------------
    def _wp_upload_image(self, cfg, image_data, filename):
        """Upload image to WordPress Media Library. Returns media ID."""
        try:
            raw = base64.b64decode(image_data)
            media_url = f"{cfg['url']}/wp-json/wp/v2/media"

            upload_headers = {}
            if 'Authorization' in cfg['headers']:
                upload_headers['Authorization'] = cfg['headers']['Authorization']
            upload_headers['Content-Disposition'] = f'attachment; filename="{filename}"'
            upload_headers['Content-Type'] = 'image/jpeg'

            resp = requests.post(
                media_url, data=raw, auth=cfg['auth'],
                headers=upload_headers, timeout=120)

            if resp.status_code in (200, 201):
                try:
                    media_id = resp.json().get('id', 0)
                    _logger.info(f"WP media uploaded: {filename} → ID {media_id}")
                    return media_id
                except Exception:
                    _logger.error(f"WP media upload: 200 OK but body not JSON. Content: {resp.text[:500]}")
                    return 0
            else:
                _logger.warning(f"WP media upload failed ({resp.status_code}): {resp.text[:300]}")
                return 0
        except Exception as e:
            _logger.error(f"WP media upload exception: {e}")
            return 0

    def _wp_upload_all_images(self, cfg):
        """Upload main + gallery images. Returns (featured_id, [gallery_ids])."""
        featured_id = 0
        gallery_ids = []

        if self.image_main:
            featured_id = self._wp_upload_image(
                cfg, self.image_main, f"{self.name}_portada.jpg")

        for idx, img in enumerate(self.image_ids.sorted('sequence'), 1):
            if img.image:
                safe_name = (img.name or f'img_{idx}').replace(' ', '_').replace('/', '_')
                media_id = self._wp_upload_image(
                    cfg, img.image, f"{self.name}_{safe_name}.jpg")
                if media_id:
                    gallery_ids.append(media_id)

        if not featured_id and gallery_ids:
            featured_id = gallery_ids[0]

        return featured_id, gallery_ids

    # -------------------------------------------------------------------------
    # BUILD HOUZEZ META
    # -------------------------------------------------------------------------
    def _build_houzez_meta(self, cfg, featured_id, gallery_ids):
        """Build ALL Houzez meta fields."""
        # Dirección para geocodificación (sin zip, mejor compatibilidad con Nominatim/Google)
        map_address = ', '.join([p for p in [
            self.street,
            self.city,
            self.state_id.name if self.state_id else None,
            self.country_id.name if self.country_id else 'Ecuador',
        ] if p])

        # GPS — usar formato fijo para evitar notación científica
        location = ''
        lat_str = ''
        lng_str = ''
        has_coords = bool(self.latitude or self.longitude)
        if has_coords:
            lat_str = f'{self.latitude:.8f}'
            lng_str = f'{self.longitude:.8f}'
            location = f'{lat_str},{lng_str},15'

        publish_location = getattr(self, 'wp_publish_location', True)
        meta = {
            # --- Información ---
            'fave_property_price': str(self.price or 0),
            'fave_property_size': str(self.area or 0),
            'fave_property_size_prefix': 'm²',
            'fave_property_land': str(self.land_area or self.area or 0),
            'fave_property_land_postfix': 'm²',
            'fave_property_bedrooms': str(self.bedrooms or 0),
            'fave_property_rooms': str(self.bedrooms or 0),
            'fave_property_bathrooms': str(self.bathrooms or 0),
            'fave_property_garage': str(self.parking_spaces or 0),
            'fave_property_garage_size': '',
            'fave_property_year': str(self.year_built or ''),
            'fave_property_id': self.name or '',

            # --- Mapa ---
            'fave_property_map': '1' if (has_coords and publish_location) else '0',
            'fave_property_location': location if publish_location else '',
            'fave_property_map_address': map_address if publish_location else '',
            'houzez_geolocation_lat': lat_str if publish_location else '',
            'houzez_geolocation_long': lng_str if publish_location else '',
            'fave_property_map_street_view': 'hide',

            # --- Dirección ---
            'fave_property_address': (self.street or '') if publish_location else '',
            'fave_property_zip': (self.zip_code or '') if publish_location else '',

            # --- Sector / Barrio ---
            'fave_property_neighborhood': (self.sector_keywords or '') if publish_location else '',

            # --- Agente ---
            'fave_agent_display_option': 'agent_info',

            # --- Config ---
            'fave_featured': '0',
            'fave_loggedintoview': '0',
            'fave_prop_homeslider': 'no',
            'fave_single_top_area': 'global',
            'fave_single_content_area': 'global',
        }

        # Agent Sync: Dynamic search or hardcoded map
        agent_user = self._wp_agent_user()
        if getattr(agent_user, 'wp_agent_id', False):
            wp_agent_id = agent_user.wp_agent_id.wp_id
            _logger.info(f"Using explicitly mapped WP Agent ID: {wp_agent_id}")
            meta['fave_agents'] = str(wp_agent_id)
            meta['fave_agents_list'] = [str(wp_agent_id)]
        else:
            agent_email = (agent_user.login or agent_user.email or '').strip()
            _logger.info(f"Searching WP Agent for Odoo User: {agent_email}")
            wp_agent_id = self._wp_find_agent_id(cfg, agent_email)
            
            if wp_agent_id:
                meta['fave_agents'] = str(wp_agent_id)
                meta['fave_agents_list'] = [str(wp_agent_id)] 
            elif cfg.get('agent_id'):
                meta['fave_agents'] = cfg['agent_id']

        # Featured image
        if featured_id:
            meta['_thumbnail_id'] = str(featured_id)

        # Gallery
        if gallery_ids:
            meta['fave_property_images'] = [str(gid) for gid in gallery_ids]

        return meta

    # -------------------------------------------------------------------------
    # STEP 1: Create/Update post (title, content, taxonomies, featured)
    # -------------------------------------------------------------------------
    def _wp_create_or_update_post(self, cfg, featured_id):
        """Create or update the WP post with taxonomies."""
        type_ids = self._get_houzez_type_ids()
        status_ids = self._get_houzez_status_ids()
        city_ids = self._get_houzez_city_ids()
        area_ids = self._get_houzez_area_ids(cfg)

        post_data = {
            'title': self.title or self.name,
            'content': self.description or '',
            'status': 'publish',
        }

        if type_ids:
            post_data['property_type'] = type_ids
        if status_ids:
            post_data['property_status'] = status_ids
        if city_ids:
            post_data['property_city'] = city_ids
        if area_ids:
            # Sector/barrio: sin esta taxonomía la web solo muestra la ciudad.
            post_data['property_area'] = area_ids
        if featured_id:
            post_data['featured_media'] = featured_id

        api_url = f"{cfg['url']}/wp-json/wp/v2/{cfg['post_type']}"
        headers = dict(cfg['headers'])
        headers['Content-Type'] = 'application/json'

        # Prevención de duplicados: Si no tenemos wp_post_id asignado en Odoo, buscar si ya existe
        # un post en WordPress con este código de propiedad (ej. PROP-0137) para no crear uno nuevo.
        if not self.wp_post_id:
            existing_ids = self._wp_find_posts_by_reference(cfg)
            if existing_ids:
                self.wp_post_id = existing_ids[0]
                _logger.info("Propiedad %s encontrada en WP con Post ID %s. Se reutiliza para evitar duplicado.", self.name, self.wp_post_id)
                # Si existían múltiples posts duplicados previos en WP, purgamos los demás
                for dup_id in existing_ids[1:]:
                    try:
                        requests.delete(f"{api_url}/{dup_id}?force=true", auth=cfg['auth'], headers=headers, timeout=20)
                        _logger.info("Post duplicado previo %s eliminado en WP.", dup_id)
                    except Exception as e_dup:
                        _logger.warning("No se pudo eliminar post duplicado %s: %s", dup_id, e_dup)

        response = None
        if self.wp_post_id:
            response = requests.post(
                f"{api_url}/{self.wp_post_id}",
                json=post_data, auth=cfg['auth'], headers=headers, timeout=120)
            if response.status_code == 404:
                self.wp_post_id = 0
                response = None

        if not response or response.status_code == 404:
            response = requests.post(
                api_url, json=post_data, auth=cfg['auth'], headers=headers, timeout=120)

        if response.status_code in (200, 201):
            data = response.json()
            # Se guarda la dirección real del post para compartirla por WhatsApp.
            if data.get('link') and data.get('link') != self.wp_link:
                self.with_context(no_wp_sync=True).write({'wp_link': data['link']})
            return data.get('id', 0)
        else:
            _logger.error(f"WP create/update error: {response.text[:500]}")
            return 0

    def _wp_find_posts_by_reference(self, cfg, prop_name=None):
        """Busca en WordPress todos los posts asociados a esta propiedad por su código (ej. PROP-0137) o título."""
        ref = prop_name or self.name
        if not ref or cfg['active'] != 'True' or not cfg['url']:
            return []

        post_type = cfg['post_type']
        found_post_ids = []
        headers = dict(cfg['headers'])

        # 1. Buscar por código de referencia en REST API
        try:
            url = f"{cfg['url']}/wp-json/wp/v2/{post_type}"
            resp = requests.get(
                url, params={'search': ref, 'per_page': 20, 'context': 'edit'},
                auth=cfg['auth'], headers=headers, timeout=20
            )
            if resp.status_code == 200:
                posts = resp.json() or []
                for p in posts:
                    p_id = p.get('id')
                    if p_id and p_id not in found_post_ids:
                        found_post_ids.append(p_id)
        except Exception as e:
            _logger.warning("Error buscando post por referencia '%s' en WP: %s", ref, e)

        # 2. Si no encontró por código y tenemos título, buscar por título
        if not found_post_ids and self.title:
            try:
                url = f"{cfg['url']}/wp-json/wp/v2/{post_type}"
                resp = requests.get(
                    url, params={'search': self.title, 'per_page': 10, 'context': 'edit'},
                    auth=cfg['auth'], headers=headers, timeout=20
                )
                if resp.status_code == 200:
                    posts = resp.json() or []
                    for p in posts:
                        p_id = p.get('id')
                        t = (p.get('title', {}).get('raw') or p.get('title', {}).get('rendered') or '').strip().lower()
                        if p_id and (t == self.title.strip().lower() or ref.lower() in t) and p_id not in found_post_ids:
                            found_post_ids.append(p_id)
            except Exception as e:
                _logger.warning("Error buscando post por título '%s' en WP: %s", self.title, e)

        return found_post_ids

    # -------------------------------------------------------------------------
    # STEP 2: Save meta via custom endpoint
    # -------------------------------------------------------------------------
    def _wp_save_meta(self, cfg, post_id, meta_dict):
        """Save all meta via custom Odoo REST endpoint in WordPress."""
        endpoint = f"{cfg['url']}/wp-json/odoo-houzez/v1/meta/{post_id}"
        headers = dict(cfg['headers'])
        headers['Content-Type'] = 'application/json'

        try:
            resp = requests.post(
                endpoint, json=meta_dict, auth=cfg['auth'],
                headers=headers, timeout=60)

            if resp.status_code in (200, 201):
                result = resp.json()
                _logger.info(f"WP meta saved for post {post_id}: {result.get('updated', 0)} fields")
                return True
            else:
                _logger.error(f"WP meta save error ({resp.status_code}): {resp.text[:300]}")
                return False
        except Exception as e:
            _logger.error(f"WP meta save exception: {e}")
            return False

    # -------------------------------------------------------------------------
    # STEP 3: Set taxonomies via custom endpoint (fallback)
    # -------------------------------------------------------------------------
    def _wp_set_taxonomies(self, cfg, post_id):
        """Set taxonomy terms via custom endpoint if REST API didn't work."""
        endpoint = f"{cfg['url']}/wp-json/odoo-houzez/v1/taxonomies/{post_id}"
        headers = dict(cfg['headers'])
        headers['Content-Type'] = 'application/json'

        tax_data = {
            'property_type': self._get_houzez_type_ids(),
            'property_status': self._get_houzez_status_ids(),
            'property_city': self._get_houzez_city_ids(),
        }

        try:
            resp = requests.post(
                endpoint, json=tax_data, auth=cfg['auth'],
                headers=headers, timeout=30)
            if resp.status_code in (200, 201):
                _logger.info(f"WP taxonomies set for post {post_id}")
                return True
            else:
                _logger.warning(f"WP taxonomy endpoint not available ({resp.status_code})")
                return False
        except Exception as e:
            _logger.warning(f"WP taxonomy set exception: {e}")
            return False

    # -------------------------------------------------------------------------
    # AUTO-GEOCODE (fallback para propiedades sin coordenadas)
    # -------------------------------------------------------------------------
    def _auto_geocode_from_address(self):
        """Geocodifica la dirección con Nominatim si la propiedad no tiene coordenadas."""
        if self.latitude and self.longitude:
            return
        parts = [p for p in [
            self.street, self.city,
            self.state_id.name if self.state_id else None,
            self.country_id.name if self.country_id else 'Ecuador',
        ] if p]
        if len(parts) < 2:
            return
        query = ', '.join(parts)
        try:
            resp = requests.get(
                'https://nominatim.openstreetmap.org/search',
                params={'q': query, 'format': 'json', 'limit': 1, 'countrycodes': 'ec'},
                headers={'User-Agent': 'OdooEstateSync/1.0'},
                timeout=10,
            )
            if resp.status_code == 200:
                data = resp.json()
                if data:
                    self.write({'latitude': float(data[0]['lat']), 'longitude': float(data[0]['lon'])})
                    _logger.info("Auto-geocoded '%s': %.6f, %.6f", query, float(data[0]['lat']), float(data[0]['lon']))
        except Exception as e:
            _logger.warning("Auto-geocode falló para '%s': %s", query, e)

    # -------------------------------------------------------------------------
    # ASYNC BACKGROUND SYNC
    # -------------------------------------------------------------------------
    def _trigger_wp_sync_async(self):
        """Lanza la sincronización con WordPress en un hilo de fondo (no bloqueante)."""
        self.ensure_one()
        dbname = self.env.cr.dbname
        uid = self.env.uid
        prop_id = self.id

        def _do_sync():
            try:
                with Registry(dbname).cursor() as cr:
                    env = api.Environment(cr, uid, {'no_wp_sync': True, 'active_test': False})
                    prop = env['estate.property'].browse(prop_id)
                    if not prop.exists():
                        return
                    # Geocodificar si no hay coordenadas
                    if not (prop.latitude and prop.longitude):
                        prop._auto_geocode_from_address()
                    cfg = prop._get_wp_config()
                    if cfg['active'] != 'True' or not cfg['url']:
                        prop.with_context(no_wp_sync=True).write({'wp_sync_state': 'idle'})
                        cr.commit()
                        return
                    featured_id, gallery_ids = prop._wp_upload_all_images(cfg)
                    wp_id = prop._wp_create_or_update_post(cfg, featured_id)
                    if wp_id:
                        meta = prop._build_houzez_meta(cfg, featured_id, gallery_ids)
                        prop._wp_save_meta(cfg, wp_id, meta)
                        prop._wp_set_taxonomies(cfg, wp_id)
                        prop.with_context(no_wp_sync=True).write({
                            'wp_post_id': wp_id,
                            'wp_published': True,
                            'wp_sync_state': 'done',
                            'wp_needs_sync': False,
                        })
                    else:
                        prop.with_context(no_wp_sync=True).write({'wp_sync_state': 'error'})
                    cr.commit()
                    _logger.info("WP sync en fondo completado: propiedad=%s post_id=%s", prop_id, wp_id)
            except Exception as e:
                _logger.error("WP sync en fondo falló: propiedad=%s error=%s", prop_id, e, exc_info=True)
                try:
                    with Registry(dbname).cursor() as cr_err:
                        env_err = api.Environment(cr_err, uid, {'no_wp_sync': True, 'active_test': False})
                        prop_err = env_err['estate.property'].browse(prop_id)
                        if prop_err.exists():
                            prop_err.with_context(no_wp_sync=True).write({'wp_sync_state': 'error'})
                            cr_err.commit()
                except Exception:
                    _logger.exception('WordPress: no se pudo marcar el error de sincronización')

        t = threading.Thread(target=_do_sync, daemon=True)
        t.start()

    # -------------------------------------------------------------------------
    # MAIN PUBLISH ACTION
    # -------------------------------------------------------------------------
    def action_publish_wordpress(self):
        """Publica/actualiza la propiedad en WordPress en segundo plano (no bloquea)."""
        self.ensure_one()
        if self.wp_sync_state == 'syncing':
            return self._show_notification(
                '⏳ Publicación en curso',
                f'La propiedad "{self.title or self.name}" ya se está subiendo a WordPress. Espera unos segundos a que termine.')

        cfg = self._get_wp_config()
        if cfg['active'] != 'True':
            return self._show_notification(
                'Integración desactivada', 'Activar en Ajustes → WordPress')
        if not cfg['url']:
            return self._show_notification(
                'Configuración incompleta', 'Falta la URL de WordPress.')

        # Marcar inmediatamente wp_sync_state = 'syncing' para bloquear el botón y dar feedback en UI
        self.with_context(no_wp_sync=True).write({'wp_sync_state': 'syncing'})
        self.env.cr.commit()

        self._trigger_wp_sync_async()
        return self._show_notification(
            '⏳ Subiendo a WordPress en segundo plano',
            f'La propiedad "{self.title or self.name}" se está publicando. '
            'En unos segundos el botón cambiará a "Quitar de Web".'
        )

    # -------------------------------------------------------------------------
    # UNPUBLISH & PURGE
    # -------------------------------------------------------------------------
    def _wp_unpublish_now(self):
        """Despublica / elimina la propiedad y cualquier duplicado de WordPress de forma síncrona.
        Retorna True si fue eliminada de WP o ya no existe allí, False si hubo error."""
        self.ensure_one()
        cfg = self._get_wp_config()

        if cfg['active'] != 'True' or not cfg['url']:
            # Si no está activa la integración o no hay URL, limpiamos las marcas locales
            self.with_context(no_wp_sync=True).write({
                'wp_published': False,
                'wp_sync_state': 'idle',
                'wp_needs_sync': False,
            })
            return True

        headers = dict(cfg['headers'])
        headers['Content-Type'] = 'application/json'
        success = True

        # 1. Eliminar por Post ID actual asignado en Odoo
        if self.wp_post_id:
            try:
                api_url = f"{cfg['url']}/wp-json/wp/v2/{cfg['post_type']}/{self.wp_post_id}?force=true"
                response = requests.delete(api_url, auth=cfg['auth'], headers=headers, timeout=30)
                if response.status_code not in (200, 204, 404):
                    _logger.error(
                        "Error al eliminar propiedad %s en WordPress (Post ID %s). Código %s: %s",
                        self.id, self.wp_post_id, response.status_code, response.text[:200]
                    )
                    success = False
                else:
                    _logger.info("Post ID %s de propiedad %s eliminado en WordPress.", self.wp_post_id, self.name)
            except Exception as e:
                _logger.error("Excepción al despublicar de WordPress propiedad %s: %s", self.id, e)
                success = False

        # 2. Buscar y purgar cualquier post huérfano o duplicado en WordPress con esta referencia (ej: PROP-0137)
        try:
            orphan_ids = self._wp_find_posts_by_reference(cfg)
            for orphan_id in orphan_ids:
                if orphan_id != self.wp_post_id:
                    try:
                        del_url = f"{cfg['url']}/wp-json/wp/v2/{cfg['post_type']}/{orphan_id}?force=true"
                        del_resp = requests.delete(del_url, auth=cfg['auth'], headers=headers, timeout=20)
                        _logger.info("Post huérfano/duplicado %s (%s) eliminado de WordPress (Status %s).", orphan_id, self.name, del_resp.status_code)
                    except Exception as e_del:
                        _logger.warning("No se pudo eliminar post huérfano %s: %s", orphan_id, e_del)
        except Exception as e_search:
            _logger.warning("Error buscando duplicados huérfanos para %s: %s", self.name, e_search)

        if success:
            self.with_context(no_wp_sync=True).write({
                'wp_post_id': 0,
                'wp_published': False,
                'wp_sync_state': 'idle',
                'wp_needs_sync': False,
            })
            _logger.info("Propiedad %s despublicada y limpiada exitosamente de WordPress.", self.id)
            return True
        return False

    def action_unpublish_wordpress(self):
        self.ensure_one()
        success = self._wp_unpublish_now()
        if success:
            return self._show_notification('Eliminado de WordPress', 'La propiedad fue borrada exitosamente de la web.')
        else:
            return self._show_notification('Error al Eliminar', 'No se pudo eliminar de WordPress en este momento. La tarea programada lo reintentará automáticamente.')

    def _show_notification(self, title, message):
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': title,
                'message': message,
                'sticky': False,
                'type': 'info',
            }
        }

    def action_unlink_wordpress(self):
        """Desvincula la propiedad de WordPress en Odoo sin borrar el post en el sitio remoto.
        Guarda el Post ID en backup para poder re-enlazar después."""
        self.ensure_one()
        backup_id = self.wp_post_id or 0
        self.write({
            'wp_published': False,
            'wp_post_id': 0,
            'wp_post_id_backup': backup_id if backup_id else self.wp_post_id_backup,
            'wp_unlinked': True,
        })
        return self._show_notification(
            'Propiedad Desvinculada',
            f'Se ha quitado el vínculo con WordPress. El post (ID: {backup_id}) sigue existiendo en tu sitio web. '
            f'Puedes re-enlazar esta propiedad en cualquier momento desde el botón "Re-enlazar".'
        )

    def action_relink_wordpress(self):
        """Restaura el vínculo con WordPress usando el Post ID guardado en backup."""
        self.ensure_one()
        if not self.wp_post_id_backup:
            return self._show_notification(
                'Sin referencia',
                'No hay Post ID de WordPress guardado. Usa el botón "Enlazar Manualmente" para vincular con un post específico.')

        # Verificar que el post aún existe en WordPress
        cfg = self._get_wp_config()
        post_exists = False
        post_title = ''
        try:
            api_url = f"{cfg['url']}/wp-json/wp/v2/{cfg['post_type']}/{self.wp_post_id_backup}"
            headers = dict(cfg['headers'])
            resp = __import__('requests').get(
                api_url, auth=cfg['auth'], headers=headers, timeout=15)
            if resp.status_code == 200:
                post_exists = True
                data = resp.json()
                post_title = data.get('title', {}).get('rendered', '')
        except Exception as e:
            _logger.warning(f"WP relink check failed: {e}")

        self.write({
            'wp_post_id': self.wp_post_id_backup,
            'wp_published': True,
            'wp_unlinked': False,
        })

        if post_exists:
            msg = f'Propiedad re-enlazada al post WordPress ID: {self.wp_post_id_backup}'
            if post_title:
                msg += f' ("{post_title}")'
            msg += '. No se modificó nada en WordPress.'
        else:
            msg = (f'Se restauró el enlace al Post ID {self.wp_post_id_backup}, '
                   f'pero no se pudo verificar que el post aún existe en WordPress. '
                   f'Verifica manualmente en tu sitio.')

        return self._show_notification('Re-enlazado a WordPress', msg)

    def action_pull_from_wordpress(self):
        """Trae los datos actuales desde WordPress y actualiza esta propiedad en Odoo.
        NO modifica nada en WordPress — solo lee y actualiza Odoo."""
        self.ensure_one()

        if not self.wp_post_id:
            return self._show_notification(
                'Sin enlace',
                'Esta propiedad no está enlazada a un post de WordPress.')

        cfg = self._get_wp_config()
        if cfg['active'] != 'True':
            return self._show_notification(
                'Integración desactivada', 'Activar en Ajustes → WordPress')

        try:
            # Usar el wizard de importación para aprovechar la cascada de meta
            ImportWizard = self.env['estate.wordpress.import.wizard']
            wizard = ImportWizard.create({'max_properties': 1})

            # Fetch post data desde la REST API
            post_type = cfg['post_type']
            api_url = f"{cfg['url']}/wp-json/wp/v2/{post_type}/{self.wp_post_id}"
            params = {'_embed': 1, 'context': 'edit'}
            resp = __import__('requests').get(
                api_url, params=params,
                auth=cfg['auth'], headers=cfg['headers'], timeout=30)

            if resp.status_code != 200:
                return self._show_notification(
                    'Error al leer WordPress',
                    f'No se pudo obtener el post ID {self.wp_post_id}. Código: {resp.status_code}')

            wp_prop = resp.json()

            # Obtener meta completo usando la cascada de estrategias
            extra_meta = wizard._fetch_single_post_meta(cfg, self.wp_post_id)

            # Mapear a vals de Odoo
            vals = wizard._map_wp_to_vals(wp_prop, extra_meta)

            # Preservar campos de enlace WP (no sobrescribir)
            vals.pop('wp_post_id', None)
            vals.pop('wp_published', None)

            # Registrar qué cambió para el chatter
            changes = []
            field_labels = {
                'price': 'Precio', 'area': 'Área', 'bedrooms': 'Habitaciones',
                'bathrooms': 'Baños', 'parking_spaces': 'Parqueaderos',
                'street': 'Dirección', 'city': 'Ciudad', 'title': 'Título',
            }
            for key, label in field_labels.items():
                old_val = getattr(self, key, None)
                new_val = vals.get(key)
                if new_val is not None and str(old_val) != str(new_val):
                    if isinstance(old_val, float) and isinstance(new_val, float):
                        if abs(old_val - new_val) < 0.01:
                            continue
                    changes.append(f"• {label}: {old_val} → {new_val}")

            if not changes:
                return self._show_notification(
                    'Sin cambios',
                    'Los datos de WordPress coinciden con los de Odoo. No se actualizó nada.')

            # Aplicar cambios con contexto no_wp_sync para evitar loop infinito
            self.with_context(no_wp_sync=True).write(vals)

            # Registrar en chatter
            change_text = '\n'.join(changes)
            self.message_post(
                body=f'<p><strong>Datos actualizados desde WordPress (Post ID: {self.wp_post_id})</strong></p>'
                     f'<pre>{change_text}</pre>',
                message_type='notification',
            )

            return self._show_notification(
                'Datos traídos de WordPress',
                f'Se actualizaron {len(changes)} campo(s) desde WordPress:\n' + '\n'.join(changes[:5]))

        except Exception as e:
            _logger.error(f"WordPress pull error: {str(e)}")
            return self._show_notification('Error de conexión', str(e))
