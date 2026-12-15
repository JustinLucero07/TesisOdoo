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

    def test_cliente_con_varios_leads_y_otra_propiedad_no_se_une(self):
        """Antes caía en el lead más reciente aunque no fuera el suyo."""
        ptype = self.env['estate.property.type'].search([], limit=1)
        prop_c = self.env['estate.property'].create({
            'title': 'Terreno C', 'price': 10, 'property_type_id': ptype.id})
        visit = self._visit(prop_c)
        self.assertFalse(visit.lead_id)
        self.assertNotIn(visit, self.lead_a.visit_ids | self.lead_b.visit_ids)

    def test_cliente_con_un_solo_lead_se_une(self):
        otro = self.env['res.partner'].create({'name': 'Cliente único'})
        lead = self.env['crm.lead'].create({
            'name': 'Lead único', 'type': 'opportunity', 'partner_id': otro.id})
        start = datetime.now() + timedelta(days=2)
        visit = self.env['calendar.event'].create({
            'name': 'Visita', 'start': start, 'stop': start + timedelta(hours=1),
            'appointment_type': 'visit', 'property_id': self.prop_a.id,
            'client_id': otro.id})
        self.assertEqual(visit.lead_id, lead)

    def test_arreglo_suelta_visitas_anteriores_al_lead(self):
        """Una visita creada antes de que existiera el lead no es de ese lead."""
        visit = self._visit(self.prop_a, lead_id=self.lead_b.id)
        self.env.cr.execute(
            "UPDATE calendar_event SET create_date = %s WHERE id = %s",
            (self.lead_b.create_date - timedelta(days=90), visit.id))
        self.env.invalidate_all()
        wrong, _linked = self.env['calendar.event']._estate_fix_lead_links()
        self.assertGreaterEqual(wrong, 1)
        visit.invalidate_recordset()
        self.assertNotEqual(visit.lead_id, self.lead_b)
