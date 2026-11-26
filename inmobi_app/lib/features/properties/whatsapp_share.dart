import 'dart:io';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';
import 'package:share_plus/share_plus.dart';

import '../../core/api/odoo_client.dart';
import '../../core/config.dart';
import '../../core/theme/app_theme.dart';
import '../../core/utils/phone_utils.dart';
import 'ficha_download.dart';
import 'property_model.dart';

/// Compartir una propiedad por WhatsApp eligiendo cómo:
///  * Enlace de la web: el mensaje lleva la página de la propiedad, que
///    WhatsApp muestra con la foto principal y el título.
///  * Fotos + texto: las fotos llegan dentro del chat, con el mensaje.
class WhatsappShare {
  WhatsappShare._();

  static Future<void> show({
    required BuildContext context,
    required OdooClient odoo,
    required Property property,
    Rect? sharePositionOrigin,
  }) async {
    // Datos frescos: desde la lista no siempre vienen la web ni las fotos.
    var published = property.wpPublished && property.wpPostId > 0;
    var webUrl = published ? property.wpUrl : '';
    var imageIds = property.imageIds;
    try {
      final rows = await odoo.searchRead(
        model: 'estate.property',
        domain: [
          ['id', '=', property.id],
        ],
        fields: const ['wp_published', 'wp_post_id', 'image_ids'],
        limit: 1,
      );
      if (rows.isNotEmpty) {
        final r = rows.first;
        final postId = r['wp_post_id'] is int ? r['wp_post_id'] as int : 0;
        published = r['wp_published'] == true && postId > 0;
        webUrl = published ? '${AppConfig.wordpressSite}/?p=$postId' : '';
        if (r['image_ids'] is List) {
          imageIds = (r['image_ids'] as List).whereType<int>().toList();
        }
      }
    } catch (_) {
      // Sin conexión: se usa lo que ya tenía la ficha.
    }
    if (!context.mounted) return;

    await showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      // Que crezca según su contenido (en pantallas bajas no cabía).
      isScrollControlled: true,
      builder: (sheetContext) => _ShareSheet(
        property: property,
        webUrl: webUrl,
        imageCount: imageIds.length,
        onLink: () {
          Navigator.of(sheetContext).pop();
          _shareLink(context, property, webUrl, sharePositionOrigin);
        },
        onPhotos: (count) {
          Navigator.of(sheetContext).pop();
          _sharePhotos(
            context,
            odoo,
            property,
            imageIds.take(count).toList(),
            webUrl,
            sharePositionOrigin,
          );
        },
      ),
    );
  }

  static Future<void> _shareLink(
    BuildContext context,
    Property property,
    String webUrl,
    Rect? origin,
  ) async {
    final message = FichaDownloader.commercialMessage(property, webUrl: webUrl);
    final ok = await PhoneUtils.shareWhatsapp(
      message,
      sharePositionOrigin: origin,
    );
    if (!ok && context.mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('No se pudo abrir WhatsApp.')),
      );
    }
  }

  static Future<void> _sharePhotos(
    BuildContext context,
    OdooClient odoo,
    Property property,
    List<int> imageIds,
    String webUrl,
    Rect? origin,
  ) async {
    final messenger = ScaffoldMessenger.of(context);
    messenger.showSnackBar(
      SnackBar(
        duration: const Duration(minutes: 1),
        content: Row(
          children: [
            const SizedBox(
              width: 16,
              height: 16,
              child: CircularProgressIndicator(
                strokeWidth: 2,
                color: Colors.white,
              ),
            ),
            const SizedBox(width: 12),
            Text('Preparando ${imageIds.length} fotos…'),
          ],
        ),
      ),
    );
    try {
      final dir = await getTemporaryDirectory();
      final files = <XFile>[];
      for (final (i, id) in imageIds.indexed) {
        final resp = await odoo.client.get<List<int>>(
          '/web/image/estate.property.image/$id/image',
          options: Options(responseType: ResponseType.bytes),
        );
        final bytes = Uint8List.fromList(resp.data ?? const []);
        if (bytes.isEmpty) continue;
        final file = File('${dir.path}/inmobi_${property.id}_${i + 1}.jpg');
        await file.writeAsBytes(bytes);
        files.add(XFile(file.path, mimeType: 'image/jpeg'));
      }
      messenger.hideCurrentSnackBar();
      if (files.isEmpty) throw Exception('sin fotos');

      // El texto va con las fotos; el menú del teléfono deja elegir WhatsApp
      // y el contacto.
      await Share.shareXFiles(
        files,
        text: FichaDownloader.commercialMessage(property, webUrl: webUrl),
        sharePositionOrigin: origin,
      );
    } catch (_) {
      messenger.hideCurrentSnackBar();
      messenger.showSnackBar(
        const SnackBar(content: Text('No se pudieron preparar las fotos.')),
      );
    }
  }
}

class _ShareSheet extends StatefulWidget {
  const _ShareSheet({
    required this.property,
    required this.webUrl,
    required this.imageCount,
    required this.onLink,
    required this.onPhotos,
  });

  final Property property;
  final String webUrl;
  final int imageCount;
  final VoidCallback onLink;
  final ValueChanged<int> onPhotos;

  @override
  State<_ShareSheet> createState() => _ShareSheetState();
}

class _ShareSheetState extends State<_ShareSheet> {
  late int _count = widget.imageCount < 5 ? widget.imageCount : 5;

  @override
  Widget build(BuildContext context) {
    final colors = AppColors.of(context);
    final hasLink = widget.webUrl.isNotEmpty;
    final hasPhotos = widget.imageCount > 0;
    final options = <int>{
      for (final n in [3, 5, 10])
        if (n <= widget.imageCount) n,
      widget.imageCount,
    }.where((n) => n > 0).toList()..sort();

    return SafeArea(
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text('Compartir por WhatsApp', style: AppType.heading),
            const SizedBox(height: 4),
            Text(
              '¿Cómo quieres compartir esta propiedad?',
              style: TextStyle(color: colors.muted),
            ),
            const SizedBox(height: 14),
            _OptionTile(
              icon: Icons.link_rounded,
              title: 'Enlace de la web',
              subtitle: hasLink
                  ? 'Se ve con la foto y el título de la propiedad.'
                  : 'No está publicada en la página web.',
              enabled: hasLink,
              onTap: widget.onLink,
            ),
            const SizedBox(height: 10),
            _OptionTile(
              icon: Icons.photo_library_outlined,
              title: 'Fotos + texto',
              subtitle: hasPhotos
                  ? 'Las fotos llegan al chat con el mensaje.'
                  : 'Esta propiedad no tiene fotos.',
              enabled: hasPhotos,
              onTap: () => widget.onPhotos(_count),
              trailing: hasPhotos
                  ? Wrap(
                      spacing: 6,
                      children: [
                        for (final n in options)
                          ChoiceChip(
                            label: Text(
                              n == widget.imageCount && n > 10 ? 'Todas' : '$n',
                            ),
                            selected: _count == n,
                            onSelected: (_) => setState(() => _count = n),
                            visualDensity: VisualDensity.compact,
                          ),
                      ],
                    )
                  : null,
            ),
          ],
        ),
      ),
    );
  }
}

class _OptionTile extends StatelessWidget {
  const _OptionTile({
    required this.icon,
    required this.title,
    required this.subtitle,
    required this.enabled,
    required this.onTap,
    this.trailing,
  });

  final IconData icon;
  final String title;
  final String subtitle;
  final bool enabled;
  final VoidCallback onTap;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) {
    final colors = AppColors.of(context);
    return Opacity(
      opacity: enabled ? 1 : 0.5,
      child: Material(
        color: colors.surfaceAlt,
        borderRadius: BorderRadius.circular(16),
        child: InkWell(
          borderRadius: BorderRadius.circular(16),
          onTap: enabled ? onTap : null,
          child: Padding(
            padding: const EdgeInsets.all(14),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Container(
                      padding: const EdgeInsets.all(9),
                      decoration: BoxDecoration(
                        color: AppColors.whatsapp.withValues(alpha: 0.14),
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: Icon(icon, color: AppColors.whatsapp, size: 22),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            title,
                            style: const TextStyle(
                              fontWeight: FontWeight.w600,
                              fontSize: 15,
                            ),
                          ),
                          const SizedBox(height: 2),
                          Text(
                            subtitle,
                            style: TextStyle(
                              color: colors.muted,
                              fontSize: 12.5,
                            ),
                          ),
                        ],
                      ),
                    ),
                    Icon(Icons.chevron_right_rounded, color: colors.mutedLight),
                  ],
                ),
                if (trailing != null && enabled) ...[
                  const SizedBox(height: 10),
                  Row(
                    children: [
                      Text(
                        'Fotos:',
                        style: TextStyle(color: colors.muted, fontSize: 12.5),
                      ),
                      const SizedBox(width: 8),
                      Expanded(child: trailing!),
                    ],
                  ),
                ],
              ],
            ),
          ),
        ),
      ),
    );
  }
}
