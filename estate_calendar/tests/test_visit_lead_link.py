# -*- coding: utf-8 -*-
from datetime import datetime, timedelta

from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install', 'estate_visit_lead')
class TestVisitLeadLink(TransactionCase):
    """Las visitas creadas sin lead (desde la app) salen en el lead de Odoo."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ptype = cls.env['estate.property.type'].create({'name': 'Terreno V'})
        cls.prop_a = cls.env['estate.property'].create({
            'title': 'Terreno A', 'price': 10, 'property_type_id': ptype.id})
        cls.prop_b = cls.env['estate.property'].create({
            'title': 'Terreno B', 'price': 10, 'property_type_id': ptype.id})
        cls.client = cls.env['res.partner'].create({'name': 'Blanca Prueba'})
        cls.lead_a = cls.env['crm.lead'].create({
            'name': 'Lead A', 'type': 'opportunity', 'partner_id': cls.client.id,
            'target_property_id': cls.prop_a.id})
        cls.lead_b = cls.env['crm.lead'].create({
            'name': 'Lead B', 'type': 'opportunity', 'partner_id': cls.client.id,
            'target_property_id': cls.prop_b.id})

    def _visit(self, prop, **extra):
        start = datetime.now() + timedelta(days=3)
        return self.env['calendar.event'].create(dict({
            'name': 'Visita app', 'start': start, 'stop': start + timedelta(hours=1),
            'appointment_type': 'visit', 'property_id': prop.id,
            'client_id': self.client.id,
        }, **extra))

    def test_visita_sin_lead_va_al_lead_de_esa_propiedad(self):
        visit = self._visit(self.prop_b)
        self.assertEqual(visit.lead_id, self.lead_b)
        self.assertIn(visit, self.lead_b.visit_ids)

    def test_si_trae_lead_se_respeta(self):
        visit = self._visit(self.prop_b, lead_id=self.lead_a.id)
        self.assertEqual(visit.lead_id, self.lead_a)
