'use strict'

// DOI reservation modal, opened from the user menu.
document.addEventListener('DOMContentLoaded', function () {
  const modal = document.getElementById('doiReservationsModal')
  if (modal === null) {
    return
  }

  const reserveButton = modal.querySelector('.btn-reserve-doi')
  const errorBox = modal.querySelector('.doi-reservations-error')
  const newDoiBox = modal.querySelector('.doi-reservations-new')
  const limitBox = modal.querySelector('.doi-reservations-limit')
  let atLimit = false

  modal.addEventListener('show.bs.modal', function () {
    errorBox.classList.add('hidden')
    newDoiBox.classList.add('hidden')
    loadReservations()
  })

  reserveButton.addEventListener('click', async function () {
    reserveButton.disabled = true
    reserveButton.innerHTML = '<i class="fa-solid fa-spinner fa-spin fa-fw" aria-hidden="true"></i> Reserving...'
    errorBox.classList.add('hidden')
    newDoiBox.classList.add('hidden')

    try {
      const doi = await Yoda.call('vault_reserve_doi', {}, { quiet: true })
      newDoiBox.innerHTML = `Your new DOI: <strong>${Yoda.htmlEncode(doi)}</strong> ${copyButton(doi)}<br>` +
        `Cite it as https://doi.org/${Yoda.htmlEncode(doi)}`
      newDoiBox.classList.remove('hidden')
      await loadReservations()
    } catch (error) {
      showError(error)
    } finally {
      reserveButton.disabled = atLimit
      reserveButton.textContent = 'Reserve a DOI'
    }
  })

  modal.addEventListener('click', function (event) {
    const button = event.target.closest('.btn-copy-doi')
    if (button !== null) {
      navigator.clipboard.writeText(button.dataset.doi)
    }
  })

  async function loadReservations () {
    let data
    try {
      data = await Yoda.call('vault_get_reserved_dois', {}, { quiet: true })
    } catch (error) {
      showError(error)
      return
    }

    // The number of open reserved DOIs is limited by the max number
    const notUsed = data.reservations.filter(reservation => reservation.status !== 'used')
    modal.querySelectorAll('.doi-reservations-max').forEach(element => { element.textContent = data.max })
    modal.querySelector('.doi-reservations-count').textContent = notUsed.length
    atLimit = notUsed.length >= data.max
    reserveButton.disabled = atLimit
    limitBox.classList.toggle('hidden', !atLimit)

    const list = modal.querySelector('.doi-reservations-list')
    if (data.reservations.length === 0) {
      list.innerHTML = '<div class="list-group-item">You have not reserved any DOIs yet.</div>'
      return
    }
    list.innerHTML = data.reservations.map(reservation => `
<div class="list-group-item d-flex align-items-center">
  <span class="me-3">${Yoda.htmlEncode(reservation.doi)}</span>
  <span class="text-muted me-auto">${statusText(reservation)}</span>
  ${copyButton(reservation.doi)}
</div>`).join('')
  }

  function statusText (reservation) {
    if (reservation.status === 'open') {
      return 'not used yet'
    }
    const name = reservation.package.split('/').pop()
    const link = `<a href="/vault/browse?dir=${encodeURIComponent(reservation.package.replace(Yoda.basePath, ''))}">${Yoda.htmlEncode(name)}</a>`
    return reservation.status === 'attached' ? `submitted with ${link}` : `used by ${link}`
  }

  function copyButton (doi) {
    // An attribute value needs quote escaping.
    const attribute = Yoda.htmlEncode(doi).replace(/"/g, '&quot;')
    return `<button type="button" class="btn btn-sm btn-outline-secondary btn-copy-doi" data-doi="${attribute}" title="Copy DOI">` +
      '<i class="fa-solid fa-copy" aria-hidden="true"></i></button>'
  }

  function showError (error) {
    // Errors are shown in the modal.
    const message = (error && error.status_info) ? error.status_info : 'Something went wrong, please try again later.'
    errorBox.textContent = message
    errorBox.classList.remove('hidden')
  }
})
