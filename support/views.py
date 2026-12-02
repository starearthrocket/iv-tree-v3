
import logging
import secrets
from decimal import Decimal

import stripe

from django.conf import settings
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .forms import DonationForm
from .models import Donation


logger = logging.getLogger(__name__)

CHECKOUT_SESSION_KEY = 'ivtree_donation_sessions'
CHECKOUT_SOURCE = 'iv-tree-support'


def support_page(request):
    """Display the support page and create Stripe Checkout sessions."""

    if request.method == 'POST':
        form = DonationForm(request.POST)

        if form.is_valid():
            amount = form.cleaned_data['amount']

            if not settings.STRIPE_SECRET_KEY:
                messages.error(
                    request,
                    'Secure payments are temporarily unavailable. '
                    'Please try again later.',
                )

                return render(
                    request,
                    'support/support.html',
                    {'form': form},
                )

            amount_in_pence = int(amount * Decimal('100'))

            return_token = secrets.token_urlsafe(32)

            success_url = (
                request.build_absolute_uri(
                    reverse('support:donation_success')
                )
                + '?session_id={CHECKOUT_SESSION_ID}'
            )

            cancel_url = (
                request.build_absolute_uri(
                    reverse('support:donation_cancel')
                )
                + f'?token={return_token}'
            )

            try:
                checkout_session = stripe.checkout.Session.create(
                    api_key=settings.STRIPE_SECRET_KEY,
                    mode='payment',
                    payment_method_types=['card'],
                    line_items=[
                        {
                            'price_data': {
                                'currency': settings.STRIPE_CURRENCY,
                                'unit_amount': amount_in_pence,
                                'product_data': {
                                    'name': 'Support I-V Tree',
                                    'description': (
                                        'Voluntary contribution '
                                        'towards the operating and '
                                        'development costs of I-V Tree.'
                                    ),
                                },
                            },
                            'quantity': 1,
                        },
                    ],
                    success_url=success_url,
                    cancel_url=cancel_url,
                    metadata={
                        'source': CHECKOUT_SOURCE,
                    },
                )

            except stripe.StripeError:
                logger.warning(
                    'Stripe Checkout session creation failed.'
                )

                messages.error(
                    request,
                    'We could not start the secure payment process. '
                    'Please try again.',
                )

                return render(
                    request,
                    'support/support.html',
                    {'form': form},
                )

            Donation.objects.create(
                user=(
                    request.user
                    if request.user.is_authenticated
                    else None
                ),
                amount=amount,
                stripe_session_id=checkout_session.id,
                payment_status=Donation.PaymentStatus.PENDING,
            )

            checkout_sessions = request.session.get(
                CHECKOUT_SESSION_KEY,
                {},
            )

            checkout_sessions[return_token] = checkout_session.id

            request.session[CHECKOUT_SESSION_KEY] = checkout_sessions

            return redirect(checkout_session.url)

    else:
        form = DonationForm()

    return render(
        request,
        'support/support.html',
        {'form': form},
    )


def checkout_matches_donation(checkout_session, donation):
    """Validate Stripe Checkout details against the local donation."""

    expected_amount = int(donation.amount * Decimal('100'))

    metadata = checkout_session.get('metadata') or {}

    return (
        checkout_session.get('id') == donation.stripe_session_id
        and checkout_session.get('mode') == 'payment'
        and checkout_session.get('amount_total') == expected_amount
        and checkout_session.get('currency')
        == settings.STRIPE_CURRENCY.lower()
        and metadata.get('source') == CHECKOUT_SOURCE
    )


def get_browser_donation(request, session_id):
    """Return a donation only to its originating browser and user."""

    if not session_id or len(session_id) > 255:
        return None

    checkout_sessions = request.session.get(
        CHECKOUT_SESSION_KEY,
        {},
    )

    if session_id not in checkout_sessions.values():
        return None

    donation = Donation.objects.filter(
        stripe_session_id=session_id,
    ).first()

    if donation is None:
        return None

    if donation.user_id is not None:
        if (
            not request.user.is_authenticated
            or request.user.pk != donation.user_id
        ):
            return None

    return donation


def render_payment_result(request, state):
    """Display an accurate payment result without changing its status."""

    return render(
        request,
        'support/donation_success.html',
        {'payment_state': state},
    )


def verify_payment_return(request, session_id, cancelled=False):
    """Verify a browser return using Stripe and the local donation."""

    donation = get_browser_donation(request, session_id)

    if donation is None:
        return render_payment_result(request, 'invalid')

    if not settings.STRIPE_SECRET_KEY:
        return render_payment_result(request, 'unavailable')

    try:
        checkout_session = stripe.checkout.Session.retrieve(
            session_id,
            api_key=settings.STRIPE_SECRET_KEY,
        )

        if not isinstance(checkout_session, dict):
            checkout_session = checkout_session.to_dict()

    except stripe.InvalidRequestError:
        return render_payment_result(request, 'invalid')

    except stripe.StripeError:
        logger.warning('Stripe payment verification failed.')

        return render_payment_result(request, 'unavailable')

    if not checkout_matches_donation(checkout_session, donation):
        logger.warning(
            'Stripe Checkout details did not match the donation.'
        )

        return render_payment_result(request, 'invalid')

    checkout_status = checkout_session.get('status')
    payment_status = checkout_session.get('payment_status')

    if checkout_status == 'complete' and payment_status == 'paid':
        return render_payment_result(request, 'paid')

    if payment_status != 'unpaid':
        return render_payment_result(request, 'invalid')

    if donation.payment_status == Donation.PaymentStatus.PAID:
        return render_payment_result(request, 'unavailable')

    if donation.payment_status == Donation.PaymentStatus.FAILED:
        return render_payment_result(request, 'failed')

    if (
        checkout_status == 'expired'
        or donation.payment_status == Donation.PaymentStatus.CANCELLED
    ):
        return render_payment_result(request, 'cancelled')

    if cancelled and checkout_status == 'open':
        return render_payment_result(request, 'cancelled')

    if checkout_status in ('open', 'complete'):
        return render_payment_result(request, 'pending')

    return render_payment_result(request, 'invalid')


@never_cache
def donation_success(request):
    """Verify the Checkout session before displaying payment success."""

    session_id = request.GET.get('session_id', '').strip()

    return verify_payment_return(request, session_id)


@never_cache
def donation_cancel(request):
    """Verify the originating Checkout session after cancellation."""

    return_token = request.GET.get('token', '').strip()

    checkout_sessions = request.session.get(
        CHECKOUT_SESSION_KEY,
        {},
    )

    session_id = checkout_sessions.get(return_token)

    return verify_payment_return(
        request,
        session_id,
        cancelled=True,
    )


@csrf_exempt
@require_POST
def stripe_webhook(request):
    """Receive verified Stripe events and update donation status."""

    payload = request.body

    signature = request.META.get(
        'HTTP_STRIPE_SIGNATURE',
        '',
    )

    webhook_secret = settings.STRIPE_WEBHOOK_SECRET

    if not webhook_secret:
        logger.error('Stripe webhook secret is not configured.')

        return HttpResponse(status=400)

    try:
        event = stripe.Webhook.construct_event(
            payload,
            signature,
            webhook_secret,
        )

    except ValueError:
        logger.warning('Invalid Stripe webhook payload.')

        return HttpResponse(status=400)

    except stripe.SignatureVerificationError:
        logger.warning('Invalid Stripe webhook signature.')

        return HttpResponse(status=400)

    event_data = event.to_dict()
    event_type = event_data.get('type')

    supported_events = (
        'checkout.session.completed',
        'checkout.session.async_payment_succeeded',
        'checkout.session.async_payment_failed',
        'checkout.session.expired',
    )

    if event_type not in supported_events:
        return HttpResponse(status=200)

    checkout_session = (
        event_data.get('data', {}).get('object', {})
    )

    stripe_session_id = checkout_session.get('id')

    if not stripe_session_id:
        return HttpResponse(status=200)

    donation = Donation.objects.filter(
        stripe_session_id=stripe_session_id,
    ).first()

    if donation is None:
        logger.warning(
            'Stripe webhook received for unknown Checkout Session.'
        )

        return HttpResponse(status=200)

    if not checkout_matches_donation(checkout_session, donation):
        logger.warning(
            'Stripe webhook details did not match the donation.'
        )

        return HttpResponse(status=200)

    payment_status = checkout_session.get('payment_status')
    checkout_status = checkout_session.get('status')

    donations = Donation.objects.filter(pk=donation.pk)

    if (
        event_type in (
            'checkout.session.completed',
            'checkout.session.async_payment_succeeded',
        )
        and payment_status == 'paid'
        and checkout_status == 'complete'
    ):
        # A verified successful payment takes precedence.
        donations.exclude(
            payment_status=Donation.PaymentStatus.PAID,
        ).update(
            payment_status=Donation.PaymentStatus.PAID,
        )

    elif (
        event_type == 'checkout.session.async_payment_failed'
        and payment_status == 'unpaid'
    ):
        # Never downgrade a confirmed payment.
        donations.filter(
            payment_status=Donation.PaymentStatus.PENDING,
        ).update(
            payment_status=Donation.PaymentStatus.FAILED,
        )

    elif (
        event_type == 'checkout.session.expired'
        and checkout_status == 'expired'
        and payment_status == 'unpaid'
    ):
        donations.filter(
            payment_status=Donation.PaymentStatus.PENDING,
        ).update(
            payment_status=Donation.PaymentStatus.CANCELLED,
        )

    return HttpResponse(status=200)
