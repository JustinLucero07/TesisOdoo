# -*- coding: utf-8 -*-
"""Compartir una propiedad por WhatsApp eligiendo cómo:

* Enlace de la web: el mensaje lleva la dirección de la propiedad en la página
  web; WhatsApp la muestra con la foto principal y el título.
* Fotos + texto: las fotos llegan dentro del chat. Desde el celular se abre el
  menú de compartir del teléfono; desde la computadora se descargan las fotos,
  se copia el texto y se abre WhatsApp para arrastrarlas al chat.
"""
import re
import urllib.parse

from odoo import api, fields, models
from odoo.exceptions import UserError


class EstateWhatsappShareWizard(models.TransientModel):
    _name = 'estate.whatsapp.share.wizard'
    _description = 'Compartir propiedad por WhatsApp'

    property_id = fields.Many2one('estate.property', required=True, readonly=True)
    mode = fields.Selection([
        ('link', 'Enlace de la web (se ve con la foto de la propiedad)'),
        ('photos', 'Fotos + texto (las fotos llegan al chat)'),
    ], string='¿Cómo compartir?', required=True, default='link')
    web_url = fields.Char(string='Enlace en la web', readonly=True)
    photo_total = fields.Integer(readonly=True)
    photo_count = fields.Integer(string='¿Cuántas fotos?', default=5)
    phone = fields.Char(
        string='Número del cliente (opcional)',
        help='Si lo pones, WhatsApp abre directo el chat con ese número. Si no, eliges el contacto.')
    message = fields.Text(string='Mensaje')

    @api.model
    def default_get(self, fields_list):
        vals = super().default_get(fields_list)
        prop = self.env['estate.property'].browse(
            vals.get('property_id') or self.env.context.get('default_property_id'))
        if prop.exists():
            url = prop._estate_web_url() or False
            mode = 'link' if url else 'photos'
            vals.update({
                'web_url': url,
                'photo_total': len(prop.image_ids),
                'photo_count': min(5, len(prop.image_ids)) or 5,
                'mode': mode,
                'message': self._build_message(prop, mode, url),
            })
        return vals

    @api.model
    def _build_message(self, prop, mode, url):
        title = prop.title or prop.name
        price = prop.rental_price if prop.offer_type == 'rent' and prop.rental_price else prop.price
        precio = ('$%s' % '{:,.0f}'.format(price or 0).replace(',', '.')) + (
            ' al mes' if prop.offer_type == 'rent' else '')
        lugar = ', '.join(p for p in [getattr(prop, 'sector', '') or '', prop.city or ''] if p)
        datos = []
        if prop.area:
            datos.append('%s m²' % '{:,.0f}'.format(prop.area).replace(',', '.'))
        if prop.bedrooms:
            datos.append('%s hab.' % prop.bedrooms)
        if prop.bathrooms:
            datos.append('%s baños' % ('%g' % prop.bathrooms))
        lines = ['Hola, te comparto esta propiedad de Inmobi:', '*%s*' % title,
                 'Precio: %s' % precio]
        if lugar:
            lines.append('Ubicación: %s' % lugar)
        if datos:
            lines.append(' · '.join(datos))
        if mode == 'link' and url:
            lines += ['', 'Mira las fotos y los detalles aquí:', url]
        elif url:
            lines += ['', 'Más detalles: %s' % url]
        return '\n'.join(lines)

    @api.onchange('mode')
    def _onchange_mode(self):
        for wiz in self:
            if wiz.property_id:
                wiz.message = self._build_message(wiz.property_id, wiz.mode, wiz.web_url)

    def _phone_digits(self):
        digits = re.sub(r'\D', '', self.phone or '')
        if digits.startswith('0'):
            digits = '593' + digits[1:]
        return digits

    def action_share(self):
        self.ensure_one()
        text = (self.message or '').strip()
        if self.mode == 'link':
            if not self.web_url:
                raise UserError(
                    'Esta propiedad no está publicada en la página web, así que no tiene '
                    'enlace. Publícala en la web o elige "Fotos + texto".')
            if self.web_url not in text:
                text = '%s\n%s' % (text, self.web_url)
            url = 'https://wa.me/%s?text=%s' % (self._phone_digits(), urllib.parse.quote(text))
            return {'type': 'ir.actions.act_url', 'url': url, 'target': 'new'}

        images = self.property_id.image_ids.filtered('image')
        if not images:
            raise UserError('Esta propiedad no tiene fotos. Súbelas en la pestaña Multimedia.')
        count = max(1, min(self.photo_count or 5, 10))
        return {
            'type': 'ir.actions.client',
            'tag': 'estate_whatsapp_photos',
            'name': 'Compartir fotos por WhatsApp',
            'target': 'new',
            'params': {
                'image_ids': images[:count].ids,
                'text': text,
                'phone': self._phone_digits(),
                'title': self.property_id.title or self.property_id.name,
            },
        }


class EstatePropertyWhatsappShare(models.Model):
    _inherit = 'estate.property'

    def action_open_whatsapp_share(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Compartir por WhatsApp',
            'res_model': 'estate.whatsapp.share.wizard',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_property_id': self.id},
        }
