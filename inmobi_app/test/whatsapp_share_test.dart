import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:inmobi_app/core/api/odoo_client.dart';
import 'package:inmobi_app/core/theme/app_theme.dart';
import 'package:inmobi_app/features/properties/property_model.dart';
import 'package:inmobi_app/features/properties/whatsapp_share.dart';

Widget _host(Property p) => MaterialApp(
  theme: AppTheme.light(),
  home: Scaffold(
    body: Builder(
      builder: (context) => Center(
        child: ElevatedButton(
          onPressed: () => WhatsappShare.show(
            context: context,
            odoo: OdooClient(),
            property: p,
          ),
          child: const Text('Compartir'),
        ),
      ),
    ),
  ),
);

void main() {
  testWidgets('Ofrece enlace de la web y fotos + texto', (tester) async {
    final p = Property(
      id: 1,
      title: 'Casa de prueba',
      reference: 'PROP-1',
      price: 135000,
      rentalPrice: 0,
      offerType: 'sale',
      state: 'available',
      city: 'Cuenca',
      area: 170,
      bedrooms: 4,
      bathrooms: 3,
      propertyTypeName: 'Casa',
      wpPublished: true,
      wpPostId: 55,
      imageIds: [1, 2, 3, 4, 5, 6, 7],
    );
    await tester.pumpWidget(_host(p));
    await tester.tap(find.text('Compartir'));
    await tester.pumpAndSettle();
    expect(find.text('Enlace de la web'), findsOneWidget);
    expect(find.text('Fotos + texto'), findsOneWidget);
    expect(
      find.text('Se ve con la foto y el título de la propiedad.'),
      findsOneWidget,
    );
    // Cantidades de fotos para elegir (3, 5 y todas = 7)
    expect(find.widgetWithText(ChoiceChip, '3'), findsOneWidget);
    expect(find.widgetWithText(ChoiceChip, '5'), findsOneWidget);
    expect(find.widgetWithText(ChoiceChip, '7'), findsOneWidget);
  });

  testWidgets('Sin publicar en la web el enlace no se puede elegir', (
    tester,
  ) async {
    final p = Property(
      id: 2,
      title: 'Casa sin web',
      imageIds: const [1],
      reference: 'PROP-1',
      price: 135000,
      rentalPrice: 0,
      offerType: 'sale',
      state: 'available',
      city: 'Cuenca',
      area: 170,
      bedrooms: 4,
      bathrooms: 3,
      propertyTypeName: 'Casa',
    );
    await tester.pumpWidget(_host(p));
    await tester.tap(find.text('Compartir'));
    await tester.pumpAndSettle();
    expect(find.text('No está publicada en la página web.'), findsOneWidget);
    final linkTile = tester.widget<InkWell>(
      find
          .ancestor(
            of: find.text('Enlace de la web'),
            matching: find.byType(InkWell),
          )
          .first,
    );
    expect(linkTile.onTap, isNull);
  });
}
