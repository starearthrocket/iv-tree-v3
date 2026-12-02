
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import stripe

from django.contrib.auth.models import User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Donation


@override_settings(
    STRIPE_SECRET_KEY='sk_test_mock',
    STRIPE_WEBHOOK_SECRET='whsec_mock',
    STRIPE_CURRENCY='gbp',
)
class DonationModelTest(TestCase):

    def test_donation_defaults(self):
        user = User.objects.create_user(username='testuser')

        donation = Donation.objects.create(
            user=user,
            amount='10.00',
            stripe_session_id='cs_test_example',
        )

        self.assertEqual(donation.user, user)
        self.assertEqual(donation.payment_status, 'PENDING')
        self.assertEqual(str(donation), '£10.00 donation')


@override_settings(
    STRIPE_SECRET_KEY='sk_test_mock',
    STRIPE_WEBHOOK_SECRET='whsec_mock',
    STRIPE_CURRENCY='gbp',
)
class SupportPageTest(TestCase):

    def test_support_page_loads(self):
        response = self.client.get(
            reverse('support:support_page')
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            'Help keep I-V Tree growing',
        )

    @patch('support.views.stripe.checkout.Session.create')
    def test_valid_donation_creates_checkout_session(self, create):
        create.return_value = Mock(
            id='cs_test_checkout',
            url='https://checkout.stripe.com/test-session',
        )

        response = self.client.post(
            reverse('support:support_page'),
            {'amount': '5.00'},
        )

        self.assertRedirects(
            response,
            'https://checkout.stripe.com/test-session',
            fetch_redirect_response=False,
        )

        donation = Donation.objects.get(
            stripe_session_id='cs_test_checkout',
        )

        self.assertEqual(str(donation.amount), '5.00')
        self.assertEqual(
            donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )

        create.assert_called_once()

    @patch('support.views.stripe.checkout.Session.create')
    def test_logged_in_donation_links_to_user(self, create):
        user = User.objects.create_user(username='supporter')
        self.client.force_login(user)

        create.return_value = Mock(
            id='cs_test_user',
            url='https://checkout.stripe.com/user-session',
        )

        self.client.post(
            reverse('support:support_page'),
            {'amount': '12.00'},
        )

        donation = Donation.objects.get(
            stripe_session_id='cs_test_user',
        )

        self.assertEqual(donation.user, user)

    def test_donation_below_minimum_is_rejected(self):
        response = self.client.post(
            reverse('support:support_page'),
            {'amount': '0.50'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Donation.objects.count(), 0)
        self.assertContains(
            response,
            'Ensure this value is greater than or equal to 1.00',
        )

    @patch('support.views.stripe.checkout.Session.create')
    def test_stripe_error_does_not_create_donation(self, create):
        create.side_effect = stripe.StripeError('Stripe test error')

        response = self.client.post(
            reverse('support:support_page'),
            {'amount': '5.00'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Donation.objects.count(), 0)
        self.assertContains(
            response,
            'We could not start the secure payment process.',
        )


@override_settings(
    STRIPE_SECRET_KEY='sk_test_mock',
    STRIPE_WEBHOOK_SECRET='whsec_mock',
    STRIPE_CURRENCY='gbp',
)
class PaymentReturnTest(TestCase):

    def setUp(self):
        self.session_id = 'cs_test_return'

        self.success_url = reverse('support:donation_success')
        self.cancel_url = reverse('support:donation_cancel')

        self.stripe_session = {
            'id': self.session_id,
            'mode': 'payment',
            'status': 'complete',
            'payment_status': 'paid',
            'amount_total': 500,
            'currency': 'gbp',
            'metadata': {
                'source': 'iv-tree-support',
            },
        }

    def start_checkout(self):
        with patch(
            'support.views.stripe.checkout.Session.create'
        ) as create:

            create.return_value = Mock(
                id=self.session_id,
                url='https://checkout.stripe.com/test-session',
            )

            response = self.client.post(
                reverse('support:support_page'),
                {'amount': '5.00'},
            )

            self.assertEqual(response.status_code, 302)

            cancel_url = urlsplit(
                create.call_args.kwargs['cancel_url']
            )

            self.checkout_cancel_url = cancel_url.path

            if cancel_url.query:
                self.checkout_cancel_url += '?' + cancel_url.query

        return Donation.objects.get(
            stripe_session_id=self.session_id,
        )

    def return_response(self, session=None):
        if session is None:
            session = self.stripe_session

        with patch(
            'support.views.stripe.checkout.Session.retrieve',
            return_value=session,
        ):
            return self.client.get(
                self.success_url,
                {'session_id': self.session_id},
            )

    def assert_not_paid(self, response):
        self.assertNotContains(response, 'Payment complete')

    def test_direct_success_page_does_not_confirm_payment(self):
        response = self.client.get(self.success_url)

        self.assertContains(response, 'Payment not verified')
        self.assert_not_paid(response)

    def test_unknown_checkout_session_is_rejected(self):
        response = self.client.get(
            self.success_url,
            {'session_id': 'cs_test_unknown'},
        )

        self.assertContains(response, 'Payment not verified')
        self.assert_not_paid(response)

    def test_other_browser_cannot_confirm_donation(self):
        self.start_checkout()

        other_browser = Client()

        response = other_browser.get(
            self.success_url,
            {'session_id': self.session_id},
        )

        self.assertContains(response, 'Payment not verified')
        self.assert_not_paid(response)

    def test_same_user_in_other_browser_cannot_confirm_donation(self):
        user = User.objects.create_user(username='donor')
        self.client.force_login(user)

        self.start_checkout()

        other_browser = Client()
        other_browser.force_login(user)

        response = other_browser.get(
            self.success_url,
            {'session_id': self.session_id},
        )

        self.assertContains(response, 'Payment not verified')
        self.assert_not_paid(response)

    def test_different_user_cannot_confirm_donation(self):
        owner = User.objects.create_user(username='owner')
        other = User.objects.create_user(username='other')

        self.client.force_login(owner)
        self.start_checkout()

        self.client.force_login(other)

        response = self.return_response()

        self.assertContains(response, 'Payment not verified')
        self.assert_not_paid(response)

    def test_verified_paid_checkout_displays_success(self):
        donation = self.start_checkout()

        response = self.return_response()

        self.assertContains(response, 'Payment complete')
        self.assertContains(
            response,
            'Thank you for supporting I-V Tree',
        )

        # Browser redirects must not modify database payment status.
        donation.refresh_from_db()

        self.assertEqual(
            donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )

    def test_unpaid_checkout_displays_pending(self):
        self.start_checkout()

        response = self.return_response({
            **self.stripe_session,
            'status': 'open',
            'payment_status': 'unpaid',
        })

        self.assertContains(response, 'Payment pending')
        self.assert_not_paid(response)

    def test_expired_checkout_displays_cancelled(self):
        self.start_checkout()

        response = self.return_response({
            **self.stripe_session,
            'status': 'expired',
            'payment_status': 'unpaid',
        })

        self.assertContains(response, 'Payment cancelled')
        self.assert_not_paid(response)

    def test_failed_donation_displays_failed(self):
        donation = self.start_checkout()

        donation.payment_status = Donation.PaymentStatus.FAILED
        donation.save(update_fields=['payment_status'])

        response = self.return_response({
            **self.stripe_session,
            'payment_status': 'unpaid',
        })

        self.assertContains(response, 'Payment failed')
        self.assert_not_paid(response)

    def test_mismatched_checkout_details_are_rejected(self):
        self.start_checkout()

        invalid_values = [
            {'id': 'cs_test_different'},
            {'amount_total': 100},
            {'currency': 'usd'},
            {'mode': 'subscription'},
            {'metadata': {'source': 'unrecognised'}},
        ]

        for values in invalid_values:
            with self.subTest(values=values):

                response = self.return_response({
                    **self.stripe_session,
                    **values,
                })

                self.assertContains(
                    response,
                    'Payment not verified',
                )
                self.assert_not_paid(response)

    def test_stripe_api_error_does_not_confirm_payment(self):
        donation = self.start_checkout()

        with patch(
            'support.views.stripe.checkout.Session.retrieve',
            side_effect=stripe.StripeError('API unavailable'),
        ):
            response = self.client.get(
                self.success_url,
                {'session_id': self.session_id},
            )

        self.assertContains(
            response,
            'Payment verification unavailable',
        )
        self.assert_not_paid(response)

        donation.refresh_from_db()

        self.assertEqual(
            donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )

    def test_direct_cancel_page_does_not_confirm_cancellation(self):
        response = self.client.get(self.cancel_url)

        self.assertContains(response, 'Payment not verified')
        self.assert_not_paid(response)

    def test_valid_cancel_return_displays_cancellation(self):
        donation = self.start_checkout()

        with patch(
            'support.views.stripe.checkout.Session.retrieve',
            return_value={
                **self.stripe_session,
                'status': 'open',
                'payment_status': 'unpaid',
            },
        ):
            response = self.client.get(
                self.checkout_cancel_url
            )

        self.assertContains(response, 'Payment cancelled')
        self.assert_not_paid(response)

        donation.refresh_from_db()

        self.assertEqual(
            donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )

    def test_cancel_return_does_not_misreport_paid_donation(self):
        self.start_checkout()

        with patch(
            'support.views.stripe.checkout.Session.retrieve',
            return_value=self.stripe_session,
        ):
            response = self.client.get(
                self.checkout_cancel_url
            )

        self.assertContains(response, 'Payment complete')


@override_settings(
    STRIPE_SECRET_KEY='sk_test_mock',
    STRIPE_WEBHOOK_SECRET='whsec_mock',
    STRIPE_CURRENCY='gbp',
)
class StripeWebhookTest(TestCase):

    def setUp(self):
        self.donation = Donation.objects.create(
            amount='10.00',
            stripe_session_id='cs_test_webhook',
            payment_status=Donation.PaymentStatus.PENDING,
        )

    def send_event(self, event_type, **overrides):
        session = {
            'id': 'cs_test_webhook',
            'mode': 'payment',
            'status': 'complete',
            'payment_status': 'paid',
            'amount_total': 1000,
            'currency': 'gbp',
            'metadata': {
                'source': 'iv-tree-support',
            },
        }

        session.update(overrides)

        event = Mock()
        event.to_dict.return_value = {
            'type': event_type,
            'data': {'object': session},
        }

        with patch(
            'support.views.stripe.Webhook.construct_event',
            return_value=event,
        ):
            response = self.client.post(
                reverse('support:stripe_webhook'),
                data=b'{}',
                content_type='application/json',
                HTTP_STRIPE_SIGNATURE='test-signature',
            )

        self.donation.refresh_from_db()

        return response

    def test_completed_checkout_marks_donation_paid(self):
        response = self.send_event(
            'checkout.session.completed'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PAID,
        )

    def test_unpaid_completed_checkout_remains_pending(self):
        self.send_event(
            'checkout.session.completed',
            payment_status='unpaid',
        )

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )

    def test_async_payment_success_marks_donation_paid(self):
        self.send_event(
            'checkout.session.async_payment_succeeded'
        )

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PAID,
        )

    def test_failed_payment_marks_donation_failed(self):
        self.send_event(
            'checkout.session.async_payment_failed',
            payment_status='unpaid',
        )

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.FAILED,
        )

    def test_expired_checkout_marks_donation_cancelled(self):
        self.send_event(
            'checkout.session.expired',
            status='expired',
            payment_status='unpaid',
        )

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.CANCELLED,
        )

    def test_paid_donation_cannot_be_downgraded(self):
        self.send_event('checkout.session.completed')

        self.send_event(
            'checkout.session.async_payment_failed',
            payment_status='unpaid',
        )

        self.send_event(
            'checkout.session.expired',
            status='expired',
            payment_status='unpaid',
        )

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PAID,
        )

    def test_duplicate_success_event_is_idempotent(self):
        self.send_event('checkout.session.completed')
        self.send_event('checkout.session.completed')

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PAID,
        )

    def test_verified_success_can_recover_failed_state(self):
        self.send_event(
            'checkout.session.async_payment_failed',
            payment_status='unpaid',
        )

        self.send_event(
            'checkout.session.async_payment_succeeded'
        )

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PAID,
        )

    def test_mismatched_webhook_details_do_not_mark_paid(self):
        invalid_values = [
            {'amount_total': 200},
            {'currency': 'usd'},
            {'mode': 'subscription'},
            {'metadata': {'source': 'unrecognised'}},
        ]

        for values in invalid_values:
            with self.subTest(values=values):
                self.send_event(
                    'checkout.session.completed',
                    **values,
                )

                self.assertEqual(
                    self.donation.payment_status,
                    Donation.PaymentStatus.PENDING,
                )

    @patch('support.views.stripe.Webhook.construct_event')
    def test_invalid_webhook_signature_returns_400(self, construct):
        construct.side_effect = (
            stripe.SignatureVerificationError(
                'Invalid signature',
                'test-signature',
            )
        )

        response = self.client.post(
            reverse('support:stripe_webhook'),
            data=b'{}',
            content_type='application/json',
            HTTP_STRIPE_SIGNATURE='test-signature',
        )

        self.assertEqual(response.status_code, 400)

        self.donation.refresh_from_db()

        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )

    def test_unknown_checkout_session_returns_200(self):
        response = self.send_event(
            'checkout.session.completed',
            id='cs_test_unknown',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.donation.payment_status,
            Donation.PaymentStatus.PENDING,
        )
