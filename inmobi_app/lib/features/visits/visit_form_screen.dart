import 'dart:async';

import 'package:flutter/material.dart';
import 'package:intl/intl.dart';
import 'package:provider/provider.dart';

import '../../core/api/odoo_client.dart';
import '../../core/theme/app_theme.dart';
import '../../core/widgets/many2one_field.dart';
import '../../core/widgets/select_field.dart';
import '../auth/auth_service.dart';
import 'visit_model.dart';
import 'visit_service.dart';

class VisitFormScreen extends StatefulWidget {
  final Visit? existing;

  final int? initialPropertyId;
  final String? initialPropertyName;
  final int? initialClientId;
  final String? initialClientName;
  final DateTime? initialDate;

  /// Lead desde el que se agenda: la visita queda en "Propiedades visitadas"
  /// de ese lead (también en Odoo).
  final int? initialLeadId;

  const VisitFormScreen({
    super.key,
    this.existing,
    this.initialPropertyId,
    this.initialPropertyName,
    this.initialClientId,
    this.initialClientName,
    this.initialDate,
    this.initialLeadId,
  });

  bool get isEdit => existing != null;

  @override
  State<VisitFormScreen> createState() => _VisitFormScreenState();
}

class _VisitFormScreenState extends State<VisitFormScreen> {
  final _formKey = GlobalKey<FormState>();
  late final OdooClient _odoo;
  late final VisitService _service;

  Many2oneValue? _property;
  Many2oneValue? _client;
  DateTime _date = DateTime.now();
  TimeOfDay _time = TimeOfDay.now();
  String _appointmentType = 'visit';
  String _visitState = 'scheduled';
  final _notesCtrl = TextEditingController();
  final _locationCtrl = TextEditingController();
  final _reminderValueCtrl = TextEditingController();
  String _reminderUnit = 'hours';

  bool _saving = false;
  String? _error;

  // Lead de la visita: al elegir el cliente se cargan sus leads y se propone
  // uno; la visita sale en las "Propiedades visitadas" de ese lead.
  List<_LeadOption> _leads = const [];
  int? _leadId;
  bool _leadTouched = false;
  bool _leadsLoading = false;
  bool _createLead = false;

  static const _typeOptions = [
    ('visit', 'Visita'),
    ('meeting', 'Reunión'),
    ('call', 'Llamada'),
    ('signing', 'Firma de contrato'),
  ];

  static const _stateOptions = [
    ('scheduled', 'Programada'),
    ('done', 'Realizada'),
    ('cancelled', 'Cancelada'),
  ];

  @override
  void initState() {
    super.initState();
    _odoo = context.read<AuthService>().odoo;
    _service = VisitService(_odoo);
    final e = widget.existing;
    if (e != null) {
      _date = e.start;
      _time = TimeOfDay.fromDateTime(e.start);
      _appointmentType = e.appointmentType;
      _visitState = e.visitState;
      _notesCtrl.text = e.notes;
      _locationCtrl.text = e.location;
      if (e.reminderValue > 0) {
        _reminderValueCtrl.text = '${e.reminderValue}';
        _reminderUnit = e.reminderUnit;
      }
      if (e.propertyId != null) {
        _property = Many2oneValue(e.propertyId!, e.propertyName);
      }
      if (e.clientId != null) {
        _client = Many2oneValue(e.clientId!, e.clientName);
      }
      _leadId = e.leadId;
      _leadTouched = e.leadId != null;
    } else {
      _leadId = widget.initialLeadId;
      _leadTouched = widget.initialLeadId != null;
      if (widget.initialPropertyId != null) {
        _property = Many2oneValue(
          widget.initialPropertyId!,
          widget.initialPropertyName ?? '',
        );
      }
      if (widget.initialClientId != null) {
        _client = Many2oneValue(
          widget.initialClientId!,
          widget.initialClientName ?? '',
        );
      }
      if (widget.initialDate != null) {
        _date = widget.initialDate!;
      }
    }
    if (_client != null) _loadLeads();
  }

  Future<void> _loadLeads() async {
    final client = _client;
    if (client == null) return;
    setState(() => _leadsLoading = true);
    try {
      final rows = await _odoo.searchRead(
        model: 'crm.lead',
        domain: [
          ['partner_id', '=', client.id],
          ['type', '=', 'opportunity'],
        ],
        fields: const ['name', 'stage_id', 'target_property_id'],
        order: 'write_date desc',
        limit: 30,
      );
      if (!mounted || _client?.id != client.id) return;
      final leads = rows.map(_LeadOption.fromJson).toList();
      // Un lead ya elegido que no es de este cliente igual se muestra.
      if (_leadTouched &&
          _leadId != null &&
          !leads.any((l) => l.id == _leadId)) {
        final name = widget.existing?.leadName ?? '';
        leads.insert(
          0,
          _LeadOption(_leadId!, name.isEmpty ? 'Lead actual' : name, '', null),
        );
      }
      setState(() {
        _leads = leads;
        final kept = _leadTouched && _leadId != null;
        if (!kept || !leads.any((l) => l.id == _leadId)) {
          if (!kept) _leadId = _suggestLead(leads);
        }
        if (leads.isNotEmpty) _createLead = false;
      });
    } catch (_) {
      // Sin conexión: se guarda con lo que haya elegido.
    } finally {
      if (mounted) setState(() => _leadsLoading = false);
    }
  }

  /// El lead con esta propiedad de interés o, si no, el más reciente.
  int? _suggestLead(List<_LeadOption> leads) {
    if (leads.isEmpty) return null;
    final match = leads.where((l) => l.propertyId == _property?.id);
    return (match.isNotEmpty ? match.first : leads.first).id;
  }

  Future<String?> _askNoLead() => showDialog<String>(
    context: context,
    builder: (ctx) => AlertDialog(
      title: const Text('Cita sin lead'),
      content: Text(
        '${_client?.name.isNotEmpty == true ? _client!.name : 'Este contacto'} '
        'no tiene un lead elegido para esta cita, así que no saldrá en las '
        'Propiedades visitadas de ningún lead.\n\n¿Qué quieres hacer?',
      ),
      actionsOverflowDirection: VerticalDirection.down,
      actionsOverflowButtonSpacing: 4,
      actions: [
        TextButton(
          onPressed: () => Navigator.of(ctx).pop('cancel'),
          child: const Text('Cancelar'),
        ),
        OutlinedButton(
          onPressed: () => Navigator.of(ctx).pop('without'),
          child: const Text('Crear cita sin lead'),
        ),
        FilledButton(
          onPressed: () => Navigator.of(ctx).pop('create'),
          child: const Text('Crear lead'),
        ),
      ],
    ),
  );

  Future<void> _pickDate() async {
    final picked = await showDatePicker(
      context: context,
      initialDate: _date,
      firstDate: DateTime.now().subtract(const Duration(days: 365)),
      lastDate: DateTime.now().add(const Duration(days: 730)),
    );
    if (picked != null) setState(() => _date = picked);
  }

  Future<void> _pickTime() async {
    final picked = await showTimePicker(context: context, initialTime: _time);
    if (picked != null) setState(() => _time = picked);
  }

  Future<void> _save() async {
    if (!_formKey.currentState!.validate()) return;
    if (_property == null) {
      setState(() => _error = 'Elige una propiedad.');
      return;
    }
    // Cita nueva de un cliente sin lead: se pregunta antes de guardar.
    if (!widget.isEdit && _client != null && _leadId == null && !_createLead) {
      final choice = await _askNoLead();
      if (!mounted || choice == null || choice == 'cancel') return;
      if (choice == 'create') setState(() => _createLead = true);
    }
    setState(() {
      _saving = true;
      _error = null;
    });

    final start = DateTime(
      _date.year,
      _date.month,
      _date.day,
      _time.hour,
      _time.minute,
    );
    final stop = start.add(const Duration(hours: 1));
    final vals = {
      'name': 'Visita: ${_property!.name}',
      'start': VisitService.formatUtc(start),
      'stop': VisitService.formatUtc(stop),
      'appointment_type': _appointmentType,
      'property_id': _property!.id,
      if (_client != null) 'client_id': _client!.id,
      // Siempre se manda (también vacío): así el servidor no lo adivina.
      if (_client != null || _leadId != null) 'lead_id': _leadId ?? false,
      if (_createLead && _leadId == null) 'estate_create_lead': true,
      if (!widget.isEdit && _odoo.userId != null) 'user_id': _odoo.userId,
      'visit_notes': _notesCtrl.text.trim(),
      'location': _locationCtrl.text.trim(),

      'whatsapp_reminder_value':
          int.tryParse(_reminderValueCtrl.text.trim()) ?? 0,
      'whatsapp_reminder_unit': _reminderUnit,
      if (widget.isEdit) 'visit_state': _visitState,
    };

    try {
      if (widget.isEdit) {
        await _service.update(widget.existing!.id, vals);
      } else {
        await _service.create(vals);
      }
      unawaited(
        VisitService.scheduleAllUpcoming(_odoo, currentUserId: _odoo.userId),
      );
      if (mounted) Navigator.of(context).pop(true);
    } catch (e) {
      setState(() => _error = 'No se pudo guardar la cita. Intenta de nuevo.');
    } finally {
      if (mounted) setState(() => _saving = false);
    }
  }

  Widget _buildLeadSection() {
    final colors = AppColors.of(context);
    if (_leadsLoading && _leads.isEmpty) {
      return const LinearProgressIndicator(minHeight: 2);
    }
    if (_leads.isEmpty) {
      return Container(
        padding: const EdgeInsets.fromLTRB(14, 12, 8, 4),
        decoration: BoxDecoration(
          color: colors.warningBg,
          borderRadius: BorderRadius.circular(12),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              'Este contacto no tiene un lead.',
              style: TextStyle(color: colors.ink, fontWeight: FontWeight.w600),
            ),
            CheckboxListTile(
              contentPadding: EdgeInsets.zero,
              controlAffinity: ListTileControlAffinity.leading,
              value: _createLead,
              onChanged: (v) => setState(() => _createLead = v ?? false),
              title: const Text('Crear lead para esta visita'),
              subtitle: const Text(
                'Con este contacto y esta propiedad como propiedad de interés.',
              ),
            ),
          ],
        ),
      );
    }
    final selected = _leads.any((l) => l.id == _leadId) ? _leadId! : 0;
    return DropdownButtonFormField<int>(
      // Se reconstruye cuando cambia la propuesta (p. ej. otra propiedad).
      key: ValueKey('lead-${_leads.length}-$selected'),
      initialValue: selected,
      isExpanded: true,
      decoration: const InputDecoration(
        labelText: 'Lead / Oportunidad',
        helperText:
            'La visita saldrá en las Propiedades visitadas de este lead.',
      ),
      items: [
        for (final l in _leads)
          DropdownMenuItem(
            value: l.id,
            child: Text(l.label, overflow: TextOverflow.ellipsis),
          ),
        const DropdownMenuItem(value: 0, child: Text('Sin lead')),
      ],
      onChanged: (v) => setState(() {
        _leadId = (v == null || v == 0) ? null : v;
        _leadTouched = true;
      }),
    );
  }

  @override
  Widget build(BuildContext context) {
    final dateFmt = DateFormat("EEEE d 'de' MMMM, y", 'es_EC');
    final colors = AppColors.of(context);
    return Scaffold(
      appBar: AppBar(title: Text(widget.isEdit ? 'Editar cita' : 'Nueva cita')),
      body: Form(
        key: _formKey,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            Many2oneField(
              label: 'Propiedad',
              odoo: _odoo,
              model: 'estate.property',
              searchField: 'title',
              required: true,
              value: _property,
              onChanged: (v) => setState(() {
                _property = v;
                // Si el lead no lo eligió el usuario, se vuelve a proponer.
                if (!_leadTouched) _leadId = _suggestLead(_leads);
              }),
            ),
            const SizedBox(height: 14),
            Many2oneField(
              label: 'Cliente',
              odoo: _odoo,
              model: 'res.partner',
              searchField: 'name',
              value: _client,
              onChanged: (v) {
                setState(() {
                  _client = v;
                  _leads = const [];
                  _leadId = null;
                  _leadTouched = false;
                  _createLead = false;
                });
                if (v != null) _loadLeads();
              },
            ),
            if (_client != null) ...[
              const SizedBox(height: 14),
              _buildLeadSection(),
            ],
            const SizedBox(height: 14),
            Row(
              children: [
                Expanded(
                  child: InkWell(
                    onTap: _pickDate,
                    borderRadius: BorderRadius.circular(12),
                    child: InputDecorator(
                      decoration: const InputDecoration(
                        labelText: 'Fecha',
                        prefixIcon: Icon(Icons.calendar_today_outlined),
                      ),
                      child: Text(
                        dateFmt.format(_date),
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: InkWell(
                    onTap: _pickTime,
                    borderRadius: BorderRadius.circular(12),
                    child: InputDecorator(
                      decoration: const InputDecoration(
                        labelText: 'Hora',
                        prefixIcon: Icon(Icons.schedule),
                      ),
                      child: Text(_time.format(context)),
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 14),
            SelectField(
              label: 'Tipo de cita',
              value: _appointmentType,
              options: _typeOptions,
              onChanged: (v) => setState(() => _appointmentType = v ?? 'visit'),
            ),
            if (widget.isEdit) ...[
              const SizedBox(height: 14),
              SelectField(
                label: 'Estado',
                value: _visitState,
                options: _stateOptions,
                onChanged: (v) =>
                    setState(() => _visitState = v ?? 'scheduled'),
              ),
            ],
            const SizedBox(height: 14),
            TextFormField(
              controller: _locationCtrl,
              decoration: const InputDecoration(
                labelText: 'Lugar de encuentro',
                prefixIcon: Icon(Icons.place_outlined),
              ),
            ),
            const SizedBox(height: 14),

            Row(
              children: [
                Expanded(
                  child: TextFormField(
                    controller: _reminderValueCtrl,
                    keyboardType: TextInputType.number,
                    decoration: const InputDecoration(
                      labelText: 'Recordar antes de',
                      hintText: 'Automático',
                      prefixIcon: Icon(Icons.notifications_active_outlined),
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: SelectField(
                    label: 'Unidad',
                    value: _reminderUnit,
                    options: ReminderUnitStyle.options,
                    onChanged: (v) =>
                        setState(() => _reminderUnit = v ?? 'hours'),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 14),
            TextFormField(
              controller: _notesCtrl,
              minLines: 3,
              maxLines: 6,
              decoration: const InputDecoration(
                labelText: 'Notas',
                alignLabelWithHint: true,
              ),
            ),
            if (_error != null) ...[
              const SizedBox(height: 12),
              Text(_error!, style: TextStyle(color: colors.danger)),
            ],
            const SizedBox(height: 24),
            ElevatedButton(
              onPressed: _saving ? null : _save,
              child: _saving
                  ? const SizedBox(
                      height: 20,
                      width: 20,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: Colors.white,
                      ),
                    )
                  : Text(widget.isEdit ? 'Guardar cambios' : 'Crear cita'),
            ),
          ],
        ),
      ),
    );
  }
}

class _LeadOption {
  final int id;
  final String name;
  final String stage;
  final int? propertyId;

  const _LeadOption(this.id, this.name, this.stage, this.propertyId);

  factory _LeadOption.fromJson(Map<String, dynamic> json) => _LeadOption(
    json['id'] as int,
    json['name'] is String ? json['name'] as String : '',
    json['stage_id'] is List ? json['stage_id'][1] as String : '',
    json['target_property_id'] is List
        ? json['target_property_id'][0] as int
        : null,
  );

  String get label => stage.isEmpty ? name : '$name · $stage';
}
