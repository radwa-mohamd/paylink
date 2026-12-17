def payment_completed(amount, biller, fee, reference):
    return (
        f"Your payment of {amount} to {biller} "
        f"was completed successfully. "
        f"Fee: {fee}. Reference: {reference}."
    )


def payment_failed(biller, reason):
    return (
        f"We couldn't complete your payment to {biller}. "
        f"Reason: {reason}. Please try again later."
    )


def payment_processing(biller, reference):
    return (
        f"Your payment to {biller} is being processed. "
        f"Your money is safe and we will tell you the result. "
        f"Reference: {reference}."
    )


def payment_refunded(amount, biller, reference):
    return (
        f"Your payment of {amount} to {biller} did not go through. "
        f"The amount was returned to your wallet. "
        f"Reference: {reference}."
    )