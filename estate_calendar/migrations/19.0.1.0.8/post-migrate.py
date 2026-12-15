# -*- coding: utf-8 -*-
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Las visitas creadas desde la app no guardaban el lead, así que no salían
    en "Propiedades visitadas" del lead en Odoo. Se unen ahora a su lead (el
    del mismo cliente, preferiblemente con esa propiedad de interés). Se
    escribe directo para no disparar avisos ni sincronizaciones de calendario."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    cr.execute("""
        SELECT id, client_id, property_id FROM calendar_event
        WHERE lead_id IS NULL AND client_id IS NOT NULL AND appointment_type IS NOT NULL
    """)
    Event = env['calendar.event']
    for event_id, client_id, property_id in cr.fetchall():
        lead_id = Event._estate_guess_lead_id(client_id, property_id)
        if lead_id:
            cr.execute("UPDATE calendar_event SET lead_id = %s WHERE id = %s", (lead_id, event_id))
    env.invalidate_all()
