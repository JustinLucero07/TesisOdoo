{
    'name': 'Agenda Inmobiliaria',
    'version': '19.0.1.0.9',
    'category': 'Real Estate',
    'summary': 'Agenda de citas integrada en el calendario estándar de Odoo',
    'description': """
        Agenda Inmobiliaria
        ===================
        * Integración en el calendario estándar (Google/Outlook sync)
        * Campos para Propiedad y Cliente en citas
        * Seguimiento de Visitas (Resultado y Valoración)
        * Recordatorios WhatsApp automáticos (Meta Cloud API)
        * Recordatorios de clientes (pólizas, cuotas, renovaciones) con aviso push
    """,
    'author': 'Inmobi Community',
    'license': 'LGPL-3',
    'depends': ['estate_management', 'estate_crm', 'estate_document', 'crm', 'calendar'],
    'data': [
        'security/ir.model.access.csv',
        'security/estate_calendar_security.xml',
        'data/estate_whatsapp_cron.xml',
        'data/estate_reminder_cron.xml',
        'report/report_weekly_calendar.xml',
        'wizards/calendar_print_wizard_views.xml',
        'views/calendar_event_views.xml',
        'views/crm_lead_views.xml',
        'views/estate_whatsapp_config_views.xml',
        'views/res_users_views.xml',
        'views/estate_advisor_unavailability_views.xml',
        'views/estate_reminder_views.xml',
        'views/estate_calendar_menus.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'estate_calendar/static/src/quick_search/*',
            'estate_calendar/static/src/visit_lead/*',
        ],
    },
    'demo': [
    ],
    'external_dependencies': {
        'python': ['requests'],
    },
    'installable': True,
    'auto_install': False,
}
