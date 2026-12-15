# -*- coding: utf-8 -*-
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """La versión anterior unía visitas sin lead al lead más reciente del
    cliente, y caían visitas en leads que no eran (p. ej. visitas de agosto en
    un lead creado en diciembre). Se sueltan las imposibles y se vuelven a
    unir solo cuando no hay duda."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    wrong, linked = env['calendar.event']._estate_fix_lead_links()
    _logger.info('Visitas: %s soltadas de un lead que no les tocaba, %s unidas a su lead.', wrong, linked)
