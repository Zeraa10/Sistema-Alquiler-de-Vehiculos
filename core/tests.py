from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from core.forms import ClienteReservaForm
from core.models import (
    CategoriaLicencia,
    Cliente,
    Devolucion,
    Factura,
    Reserva,
    SubcategoriaLicencia,
    Vehiculo,
)


class BaseTestCase(TestCase):
    """Datos comunes: una licencia, dos clientes y dos vehículos."""

    @classmethod
    def setUpTestData(cls):
        # La migración 0002 ya carga las licencias por defecto (A1, A2, B1, B2...).
        categoria, _ = CategoriaLicencia.objects.get_or_create(
            codigo="B", defaults={"descripcion": "Automóviles"}
        )
        cls.licencia, _ = SubcategoriaLicencia.objects.get_or_create(
            codigo="B1", defaults={"descripcion": "Automóviles particulares", "categoria": categoria}
        )
        cls.cliente = cls.crear_cliente("ana@example.com", "Ana")
        cls.otro_cliente = cls.crear_cliente("luis@example.com", "Luis")
        cls.vehiculo = Vehiculo.objects.create(
            marca="Mazda", modelo="2", placa="ABC123", costo_dia=Decimal("100000")
        )
        cls.vehiculo_2 = Vehiculo.objects.create(
            marca="Renault", modelo="Logan", placa="XYZ789", costo_dia=Decimal("80000")
        )
        cls.hoy = date.today()

    @classmethod
    def crear_cliente(cls, email, nombre):
        user = User.objects.create_user(username=email, email=email, password="ClaveSegura123")
        return Cliente.objects.create(
            user=user, nombre=nombre, apellido="Prueba", licencia=cls.licencia
        )

    def crear_reserva(self, cliente=None, vehiculo=None, dias=3, estado="pendiente", inicio=None):
        vehiculo = vehiculo or self.vehiculo
        inicio = inicio or self.hoy
        fin = inicio + timedelta(days=dias - 1)
        return Reserva.objects.create(
            cliente=cliente or self.cliente,
            vehiculo=vehiculo,
            fecha_inicio=inicio,
            fecha_fin=fin,
            total=vehiculo.costo_dia * dias,
            estado=estado,
        )


class ReglasDeNegocioTests(BaseTestCase):

    def test_total_cuenta_el_dia_de_inicio_y_el_de_fin(self):
        reserva = Reserva(
            vehiculo=self.vehiculo,
            fecha_inicio=self.hoy,
            fecha_fin=self.hoy + timedelta(days=2),
        )
        self.assertEqual(reserva.calcular_total(), Decimal("300000"))

    def test_factura_automatica_es_unica_por_reserva(self):
        reserva = self.crear_reserva(estado="confirmada")
        factura = reserva.crear_factura_automatica()
        reserva.refresh_from_db()
        self.assertEqual(factura.monto, reserva.total)
        self.assertTrue(factura.numero.startswith(f"FCT-{reserva.pk}-"))
        self.assertEqual(reserva.crear_factura_automatica(), factura)
        self.assertEqual(Factura.objects.count(), 1)

    def test_penalizacion_por_atraso_es_50_por_ciento_diario(self):
        reserva = self.crear_reserva(estado="confirmada", dias=3)
        devolucion = Devolucion(
            reserva=reserva,
            fecha_devolucion=reserva.fecha_fin + timedelta(days=2),
            estado_devolucion="atrasado",
        )
        self.assertEqual(devolucion.calcular_penalizacion(), Decimal("100000"))

    def test_penalizacion_por_dano_es_20_por_ciento_del_total(self):
        reserva = self.crear_reserva(estado="confirmada", dias=3)
        devolucion = Devolucion(
            reserva=reserva, fecha_devolucion=reserva.fecha_fin, estado_devolucion="danado"
        )
        self.assertEqual(devolucion.calcular_penalizacion(), Decimal("60000"))

    def test_entrega_a_tiempo_no_tiene_penalizacion(self):
        reserva = self.crear_reserva(estado="confirmada")
        devolucion = Devolucion(
            reserva=reserva, fecha_devolucion=reserva.fecha_fin, estado_devolucion="entregado"
        )
        self.assertEqual(devolucion.calcular_penalizacion(), Decimal("0"))

    def test_penalizacion_se_suma_a_la_factura(self):
        reserva = self.crear_reserva(estado="confirmada", dias=3)
        reserva.crear_factura_automatica()
        devolucion = Devolucion.objects.create(
            reserva=reserva, fecha_devolucion=reserva.fecha_fin, estado_devolucion="danado"
        )
        devolucion.calcular_penalizacion()
        factura = devolucion.actualizar_factura_con_penalizacion()
        self.assertEqual(factura.monto, Decimal("360000"))


class ReservaFormTests(BaseTestCase):

    def datos(self, vehiculo, inicio, fin):
        return {"vehiculo": vehiculo.pk, "fecha_inicio": inicio, "fecha_fin": fin}

    def test_fecha_fin_anterior_a_inicio_es_invalida(self):
        form = ClienteReservaForm(
            data=self.datos(self.vehiculo, self.hoy, self.hoy - timedelta(days=1))
        )
        self.assertFalse(form.is_valid())

    def test_no_permite_reservas_que_se_cruzan(self):
        self.crear_reserva(vehiculo=self.vehiculo_2, inicio=self.hoy, dias=5)
        Vehiculo.objects.filter(pk=self.vehiculo_2.pk).update(disponible=True)
        form = ClienteReservaForm(
            data=self.datos(self.vehiculo_2, self.hoy + timedelta(days=2), self.hoy + timedelta(days=8))
        )
        self.assertFalse(form.is_valid())
        self.assertIn("reservado", str(form.errors))

    def test_editar_no_choca_con_la_misma_reserva(self):
        reserva = self.crear_reserva(dias=3)
        Vehiculo.objects.filter(pk=self.vehiculo.pk).update(disponible=False)
        form = ClienteReservaForm(
            instance=reserva,
            data=self.datos(self.vehiculo, self.hoy, self.hoy + timedelta(days=4)),
        )
        self.assertTrue(form.is_valid(), form.errors)


class PanelClienteTests(BaseTestCase):

    def setUp(self):
        self.client.force_login(self.cliente.user)

    def test_el_total_lo_calcula_el_servidor(self):
        """Aunque el navegador envíe otro total, se guarda el calculado."""
        respuesta = self.client.post(reverse("cliente_nueva_reserva"), {
            "vehiculo": self.vehiculo.pk,
            "fecha_inicio": self.hoy,
            "fecha_fin": self.hoy + timedelta(days=1),
            "total": "1",
        })
        self.assertEqual(respuesta.status_code, 302)
        reserva = Reserva.objects.get(cliente=self.cliente)
        self.assertEqual(reserva.total, Decimal("200000"))
        self.vehiculo.refresh_from_db()
        self.assertFalse(self.vehiculo.disponible)

    def test_cancelar_marca_cancelada_y_no_borra(self):
        reserva = self.crear_reserva(estado="confirmada")
        reserva.crear_factura_automatica()
        Vehiculo.objects.filter(pk=self.vehiculo.pk).update(disponible=False)

        respuesta = self.client.post(reverse("cliente_reserva_cancelar", args=[reserva.pk]))

        self.assertRedirects(respuesta, reverse("cliente_mis_reservas"), fetch_redirect_response=False)
        reserva.refresh_from_db()
        self.assertEqual(reserva.estado, "cancelada")
        self.assertTrue(Factura.objects.filter(reserva=reserva).exists())
        self.vehiculo.refresh_from_db()
        self.assertTrue(self.vehiculo.disponible)

    def test_no_puede_ver_reservas_de_otro_cliente(self):
        ajena = self.crear_reserva(cliente=self.otro_cliente)
        respuesta = self.client.get(reverse("cliente_reserva_detail", args=[ajena.pk]))
        self.assertEqual(respuesta.status_code, 404)

    def test_no_puede_cancelar_reservas_de_otro_cliente(self):
        ajena = self.crear_reserva(cliente=self.otro_cliente)
        respuesta = self.client.post(reverse("cliente_reserva_cancelar", args=[ajena.pk]))
        self.assertEqual(respuesta.status_code, 404)
        ajena.refresh_from_db()
        self.assertEqual(ajena.estado, "pendiente")

    def test_cliente_no_entra_a_vistas_de_administrador(self):
        respuesta = self.client.get(reverse("vehiculo_list"))
        self.assertRedirects(respuesta, reverse("panel_cliente"), fetch_redirect_response=False)


class AccesoTests(BaseTestCase):

    def test_panel_cliente_exige_login(self):
        respuesta = self.client.get(reverse("cliente_mis_reservas"))
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn(reverse("login"), respuesta.url)

    def test_registro_crea_usuario_y_cliente(self):
        respuesta = self.client.post(reverse("register"), {
            "nombre": "Sara",
            "apellido": "Gómez",
            "email": "sara@example.com",
            "password": "ClaveSegura123",
            "licencia": self.licencia.pk,
            "telefono": "3000000000",
        })
        self.assertEqual(respuesta.status_code, 302)
        cliente = Cliente.objects.get(user__email="sara@example.com")
        self.assertEqual(cliente.nombre, "Sara")
        self.assertTrue(cliente.user.check_password("ClaveSegura123"))
