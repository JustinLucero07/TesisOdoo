# -*- coding: utf-8 -*-
import base64
import urllib.parse

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, tagged

# PNG de 1x1 para las fotos de prueba
_PNG = base64.b64encode(bytes.fromhex(
    '89504e470d0a1a0a0000000d4948445200000001000000010806000000'
    '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082'))


@tagged('post_install', '-at_install', 'estate_whatsapp_share')
class TestWhatsappShare(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.config_parameter'].sudo().set_param('estate_wp.url', 'https://inmobi.com.ec')
        ptype = cls.env['estate.property.type'].create({'name': 'Casa WA'})
        cls.prop = cls.env['estate.property'].create({
            'title': 'Casa para compartir', 'price': 135000.0, 'city': 'Cuenca',
            'property_type_id': ptype.id, 'state': 'available', 'area': 170, 'bedrooms': 4,
        })
        for i in range(7):
            cls.env['estate.property.image'].create({
                'property_id': cls.prop.id, 'image': _PNG, 'name': 'Foto %d' % i})

    def _wizard(self):
        return self.env['estate.whatsapp.share.wizard'].with_context(
            default_property_id=self.prop.id).create({})

    def test_sin_publicar_ofrece_fotos(self):
        wiz = self._wizard()
        self.assertFalse(wiz.web_url)
        self.assertEqual(wiz.mode, 'photos')
        wiz.mode = 'link'
        with self.assertRaises(UserError):
            wiz.action_share()

    def test_enlace_de_la_web(self):
        self.prop.with_context(no_wp_sync=True).write({
            'wp_published': True, 'wp_post_id': 321,
            'wp_link': 'https://inmobi.com.ec/propiedad/casa-para-compartir/'})
        wiz = self._wizard()
        self.assertEqual(wiz.mode, 'link')
        wiz.phone = '0991234567'
        action = wiz.action_share()
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertTrue(action['url'].startswith('https://wa.me/593991234567?text='))
        text = urllib.parse.unquote(action['url'].split('text=')[1])
        self.assertIn('https://inmobi.com.ec/propiedad/casa-para-compartir/', text)
        self.assertIn('$135.000', text)

    def test_enlace_sin_direccion_guardada_usa_el_id(self):
        self.prop.with_context(no_wp_sync=True).write({'wp_published': True, 'wp_post_id': 77})
        self.assertEqual(self.prop._estate_web_url(), 'https://inmobi.com.ec/?p=77')

    def test_fotos_y_texto(self):
        wiz = self._wizard()
        wiz.write({'mode': 'photos', 'photo_count': 3})
        action = wiz.action_share()
        self.assertEqual(action['tag'], 'estate_whatsapp_photos')
        self.assertEqual(len(action['params']['image_ids']), 3)
        self.assertIn('Casa para compartir', action['params']['text'])
        url = self.env['estate.property.image'].browse(
            action['params']['image_ids']).estate_share_zip_url()
        self.assertIn('/web/content/estate.property.image.download/', url)
