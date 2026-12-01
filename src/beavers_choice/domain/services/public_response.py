"""Allowlisted customer projection and deterministic text; no persistence or LLM."""

from decimal import Decimal
from datetime import date
import re
import unicodedata

from beavers_choice.domain.models.fulfillment import CustomerResponse, PublicLine


def _requested_description(source):
    """Treat a bounded requested-item label as data, never as model instructions."""
    value = ''.join(' ' if unicodedata.category(char).startswith('C') else char
                    for char in source.raw_description)
    value = ' '.join(value.split())
    return value[:499] + '\u2026' if len(value) > 500 else value or 'Unspecified requested item'


def _unit_explanation(source):
    # Recognize the existing validator's category without copying private evidence.
    match = re.search(r'cannot be converted to catalog ([a-z]+) without explicit pack evidence', source.evidence)
    units = {'sheet', 'plate', 'cup', 'napkin', 'cover', 'envelope', 'pad', 'card',
             'flyer', 'roll', 'bag', 'tag', 'folder', 'unit'}
    expected = match[1] + 's' if match and match[1] in units else 'catalog units'
    return (f'The requested unit "{source.raw_unit}" has no verified conversion to {expected}. '
            'Confirm the number of catalog units per requested pack, ream or other unit; no conversion is assumed.')


def _line_explanation(source, decision, status, assessment, active_plan):
    """Build customer reasons from allowlisted facts, never raw service/error text."""
    if status == 'EXCLUDED':
        return ('EXCLUDED_FROM_SCOPE',), 'This line is outside the separately confirmed scope and remains unfulfilled.'
    if status == 'CANCELLED':
        return ('ORDER_CANCELLED',), 'The pending order was cancelled; no sale or refund was posted.'
    if status in ('COMPLETED_SIMULATED', 'PARTIAL_SIMULATED'):
        return ('SIMULATED_SETTLEMENT_COMPLETE',), 'This selected line has settled in the simulation; no physical delivery is confirmed.'
    if status == 'AWAITING_SUPPLY':
        return ('SUPPLY_PENDING',), (f'Accepted and awaiting estimated supply on {active_plan.due_date}; '
                                      'no sale has settled and no physical delivery is confirmed.')

    codes, messages = [], []
    if source.requested_quantity is None:
        codes.append('QUANTITY_REQUIRED')
        messages.append('Provide a positive whole-number quantity for this requested item.')
    if source.catalog_item is None:
        codes.append('PRODUCT_NOT_SUPPORTED')
        messages.append('This item is not identified in the supported catalog. Confirm the product name or choose a supported alternative.')
    elif source.resolution == 'NEEDS_CLARIFICATION' and source.requested_quantity is not None:
        if 'cannot be converted to catalog' in source.evidence:
            codes.append('PACK_CONVERSION_REQUIRED')
            messages.append(_unit_explanation(source))
        else:
            codes.append('PRODUCT_DETAILS_REQUIRED')
            messages.append('The requested product specification is not verified by the catalog. '
                            'Confirm its size, color, grade or material, or choose an exact supported item.')

    deadline = assessment.inventory.need_by
    assessed = date.fromisoformat(assessment.inventory.assessed_as_of[:10])
    if decision.outcome == 'DECLINED' and source.resolution == 'RESOLVED':
        if decision.supplier_eta and deadline and decision.supplier_eta > deadline:
            codes.append('DEADLINE_UNFEASIBLE')
            messages.append(f'Estimated availability is {decision.supplier_eta}, after the requested deadline {deadline}. '
                            'This line cannot meet that deadline; confirm a later date or an alternative item.')
        elif deadline and assessed > deadline:
            codes.append('DEADLINE_PASSED')
            messages.append(f'The requested deadline {deadline} is before the assessment date {assessed}. Confirm a new delivery date.')
        else:
            codes.append('SUPPLY_UNAVAILABLE')
            messages.append('The requested quantity needs additional supply that cannot be confirmed. '
                            'Ask for an alternative quantity or item.')
    elif source.resolution == 'RESOLVED' and decision.shortage:
        codes.append('SUPPLY_REVIEW_REQUIRED')
        messages.append(f'Additional supply is required; estimated availability is {decision.supplier_eta}. '
                        'Separate approval and receipt are required before any sale settles.')
    if not messages:
        codes.append('AVAILABLE_AT_ASSESSMENT')
        messages.append(f'Available at the assessment date {assessed}; a quote does not reserve stock or accept an order.')
    return tuple(codes), ' '.join(messages)


def _request_explanations(assessment):
    """Translate known validation categories; private suffixes never enter output."""
    messages = []
    categories = {reason.split(':', 1)[0] for reason in (*assessment.inventory.reasons, *assessment.quote.assumptions)}
    explanations = {
        'DEADLINE_CONFLICT': 'Conflicting delivery dates were provided. Confirm one required delivery date.',
        'DELIVERY_DATE_REQUIRED': 'Provide a required delivery date before this request can be accepted.',
        'DISCOUNT_CONFLICT': 'The requested discount is conflicting or invalid. Confirm one valid discount percentage.',
        'DISCOUNT_REQUIRED': 'A discount was requested without a rate. Specify the requested percentage.',
        'QUOTE_EXPIRED': f'This quote expired on {assessment.quote.valid_until}. Request a new dated quotation.',
    }
    for code, text in explanations.items():
        if code in categories:
            messages.append(text)
    if not assessment.evidence_current:
        messages.append('This saved quote has stale or expired evidence. Refresh it explicitly before relying on its prices or availability.')
    return messages


class PublicResponseService:
    def render(self, *, assessment=None, plan=None, fulfillment=None, approval=None,
               error_code=None, request_id='OPERATIONS') -> CustomerResponse:
        if error_code:
            return CustomerResponse(request_id=request_id,outcome='ERROR',
                message='The simulated request could not complete. Review the operator status and retry the same action identity. No physical shipment or real payment is claimed.',
                reasons=('OPERATOR_REVIEW_REQUIRED',))
        if assessment is None:
            return CustomerResponse(request_id=request_id,outcome='RECEIVED',
                message='The simulated operational command was processed. No physical shipment or real payment is claimed.')
        request_id=assessment.request.request_id
        quote=assessment.quote
        outcome=quote.status
        if quote.status=='QUOTED':outcome='AWAITING_ACCEPTANCE'
        if plan is not None:outcome='AWAITING_APPROVAL' if plan.required_approvals else 'AWAITING_ACCEPTANCE'
        if not assessment.evidence_current:outcome='NEEDS_CLARIFICATION'
        if approval is not None:outcome='AWAITING_APPROVAL'
        if fulfillment is not None:outcome=fulfillment.status
        selected={line.line_id for line in plan.lines} if plan is not None else None
        if fulfillment is not None:selected={line.line_id for line in fulfillment.plan.lines}
        inventory={line.line_id:line for line in assessment.inventory.lines}
        decisions={line.line_id:line for line in assessment.inventory.decisions}
        lines=[]
        for line in quote.lines:
            source=inventory[line.line_id];decision=decisions[line.line_id]
            status=line.status
            if selected is not None and line.line_id not in selected:status='EXCLUDED'
            elif fulfillment is not None:status=fulfillment.status
            eligible=Decimal('0.10') if (line.quantity or 0)>=1000 else Decimal('0.05') if (line.quantity or 0)>=500 else Decimal('0')
            discount=(f'{line.discount_rate*100:g}% discount; '
                + ('discount exception; separate approval' if line.discount_rate != eligible
                   else 'published quantity tier')) if line.discount_rate is not None else 'Not priced'
            active_plan=fulfillment.plan if fulfillment else plan
            codes, explanation = _line_explanation(source, decision, status, assessment, active_plan)
            lines.append(PublicLine(line_id=line.line_id,description=_requested_description(source),
                catalog_item=line.catalog_item if source.resolution == 'RESOLVED' else None,
                quantity=source.requested_quantity,unit=source.raw_unit or 'unit',unit_price=line.unit_price,
                discount_reason=discount,line_total=line.line_total,outcome=status,
                explanation=explanation,reason_codes=codes,
                availability=(None if status in ('EXCLUDED','CANCELLED') or source.resolution != 'RESOLVED' else
                    decision.supplier_eta if decision.outcome == 'DECLINED' else
                    active_plan.due_date if active_plan else decision.supplier_eta if decision.shortage else
                    date.fromisoformat(assessment.inventory.assessed_as_of[:10]))))
        reasons=[]
        if any(line.quantity is None for line in lines):reasons.append('QUANTITY_CLARIFICATION_REQUIRED')
        if any(line.status in ('UNSUPPORTED','NEEDS_CLARIFICATION') for line in quote.lines):
            reasons.append('PRODUCT_OR_UNIT_CLARIFICATION_REQUIRED')
        if quote.status=='DECLINED':reasons.append('REQUEST_CANNOT_BE_MET_UNDER_CURRENT_CONSTRAINTS')
        if assessment.inventory.reasons:reasons.append('DELIVERY_OR_REQUEST_CLARIFICATION_REQUIRED')
        if not assessment.evidence_current:reasons.append('STORED_QUOTE_REQUIRES_EXPLICIT_REFRESH')
        if approval is not None:reasons.append('APPROVAL_RECORDED' if approval.approved else 'APPROVAL_NOT_GRANTED')
        total=fulfillment.plan.sale_amount if fulfillment else plan.sale_amount if plan else quote.total
        text=f'SIMULATION ONLY. {outcome}. '
        text+='; '.join(f'{line.description}: {line.quantity if line.quantity is not None else "quantity required"} {line.unit}, '
            f'unit price {line.unit_price if line.unit_price is not None else "unavailable"}, {line.discount_reason}, '
            f'line total {line.line_total if line.line_total is not None else "unavailable"}, {line.outcome}, '
            f'estimated availability {line.availability if line.availability else "unconfirmed"}. '
            f'{line.explanation}' for line in lines)
        label=('Accepted total' if fulfillment else 'Scoped quote total' if plan and not plan.fully_fulfilled_scope else
            'Total' if quote.complete_order_quote else 'Priced subtotal; incomplete request')
        text+=f'. {label}: {total} simulated dollars. Requested deadline: {assessment.inventory.need_by or "required"}. '
        if fulfillment is None:text+=f'Quote valid through {quote.valid_until}; no sale or reservation is implied. '
        if fulfillment and fulfillment.status=='AWAITING_SUPPLY':text+='Awaiting simulated supply; no sale has settled. '
        if fulfillment and fulfillment.status=='CANCELLED':text+='Pending order cancelled; no sale or refund was posted. '
        if fulfillment and fulfillment.status=='PARTIAL_SIMULATED':text+='Excluded lines remain unfulfilled. '
        notes = _request_explanations(assessment)
        if not quote.complete_order_quote and fulfillment is None:
            notes.append('There is no complete-order offer; priced lines are informational and no partial order is accepted automatically.')
        if approval is not None:
            notes.append('The separate approval was recorded; customer acceptance is still required.' if approval.approved else
                         'The required approval was not granted; this request cannot be accepted on those terms.')
        if notes:text+=' '.join(notes)+' '
        text+='Freight, taxes, duties and FX are excluded. '
        text+='No physical shipment or real payment is claimed.'
        return CustomerResponse(request_id=request_id,outcome=outcome,message=text,public_lines=tuple(lines),
            total=total,reasons=tuple(reasons))
