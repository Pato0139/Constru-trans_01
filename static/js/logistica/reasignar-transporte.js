window.AppPageLifecycle.onPageLoad(function() {
  const form = document.getElementById('reasignar-form');
  if (!form || form.dataset.transportBound) return;
  form.dataset.transportBound = 'true';
  const driver = document.getElementById('id_conductor');
  const vehicle = document.getElementById('id_vehiculo');
  const reason = document.getElementById('id_motivo');
  const preview = document.getElementById('propuesta-asignacion');
  const reasonRequired = document.getElementById('detalle-motivo-obligatorio');
  const reasonOptional = document.getElementById('detalle-motivo-opcional');
  const driverOld = form.dataset.driverName;
  const vehicleOld = form.dataset.vehiclePlate;
  function updatePreview() {
    const driverNew = driver.value ? (driver.selectedOptions[0].dataset.nombre || driver.selectedOptions[0].text) : driverOld;
    const selectedVehicle = vehicle.selectedOptions[0];
    const vehicleNew = vehicle.value
      ? (selectedVehicle.dataset.nombre || selectedVehicle.text)
      : (vehicle.required ? 'Selecciona un vehículo disponible.' : vehicleOld);
    preview.textContent = `${driverNew} · ${vehicleNew}`;
  }
  function updateReasonHint() {
    const otherReason = reason.value === 'otro';
    reasonRequired.hidden = !otherReason;
    reasonOptional.hidden = otherReason;
  }
  const currentDriver = form.dataset.driverId;
  const currentVehicle = form.dataset.vehicleId;
  const vehicleHelp = document.getElementById('reasignacion-vehiculo-ayuda');

  const weight = document.getElementById('id_peso_toneladas');
  const weightGroup = document.getElementById('carga-emergencia');
  function updateVehicles() {
    const driverId = driver.value || currentDriver;
    const driverOption = Array.from(driver.options).find(option => option.value === driverId);
    const activeVehicle = driver.value ? driverOption?.dataset.vehiculoActivo : form.dataset.driverActiveVehicle;
    const reservedVehicle = driver.value ? driverOption?.dataset.vehiculoReservado : form.dataset.driverReservedVehicle;
    const choices = Array.from(vehicle.options);

    const emergency = reason.value === 'emergencia_carga';
    weightGroup.hidden = !emergency;
    weight.required = emergency && !weight.disabled;
    if (!emergency && !weight.disabled) weight.value = '';
    const atLimit = choices.filter(option => option.dataset.conductor === driverId && option.dataset.enUso).length >= 2;
    const primary = activeVehicle && choices.find(option => option.value === activeVehicle);
    const capacity = Number(primary?.dataset.capacidad);
    const load = weight.valueAsNumber;
    choices.forEach(option => {
      if (!option.value) return;
      const occupiedCurrent = driverId !== currentDriver && option.value === currentVehicle &&
        Boolean(option.dataset.enUso);
      if (occupiedCurrent) {
        option.hidden = true;
      } else if (emergency) {
        const transfer = option.value === currentVehicle && !option.dataset.enUso &&
          ['disponible', 'en_ruta'].includes(option.dataset.estado);
        const available = !option.dataset.conductor && option.dataset.estado === 'disponible';
        const larger = Number(option.dataset.capacidad) > capacity;
        option.hidden = atLimit || !currentDriver || driverId === currentDriver || !activeVehicle ||
          !larger || (!transfer && !available) || Boolean(option.dataset.enUso) ||
          (load > 0 && Number(option.dataset.capacidad) < load);
      } else if (activeVehicle) {
        option.hidden = option.value !== activeVehicle;
      } else {
        const owner = option.dataset.conductor;
        const canTransfer = option.value === currentVehicle && !option.dataset.enUso;
        option.hidden = Boolean(owner && owner !== driverId && !canTransfer)
          || Boolean(option.dataset.enUso && owner !== driverId);
      }
    });
    const current = choices.find(option => option.value === currentVehicle);
    const keepCurrent = choices.find(option => !option.value);
    const canKeep = Boolean(current && !current.hidden && (!activeVehicle || activeVehicle === currentVehicle));
    vehicle.required = emergency || !canKeep;
    keepCurrent.hidden = false;

    if (emergency) {
      keepCurrent.hidden = false;
      keepCurrent.textContent = 'Selecciona un vehículo de mayor capacidad';
      if (vehicle.selectedOptions[0]?.hidden) vehicle.value = '';
      vehicleHelp.textContent = atLimit
        ? 'El conductor ya tiene dos vehículos asignados.'
        : !primary || driverId === currentDriver
        ? 'Selecciona otro conductor que ya tenga entregas activas.'
        : `Vehículo habitual: ${primary.dataset.nombre} (${capacity} t). La carga debe superar esa capacidad.`;
      vehicle.dispatchEvent(new Event('change', { bubbles: true }));
      return;
    }
    keepCurrent.textContent = canKeep ? 'Conservar vehículo actual' : 'Selecciona un vehículo disponible';
    if (activeVehicle) {
      vehicle.value = choices.some(option => option.value === activeVehicle && !option.hidden) ? activeVehicle : '';
    } else {
      const selected = vehicle.selectedOptions[0];
      const preferred = choices.find(option => option.value === reservedVehicle && !option.hidden);
      if (!selected?.value || selected.hidden) vehicle.value = preferred?.value || '';
    }

    vehicleHelp.textContent = activeVehicle
      ? 'Este conductor tiene entregas activas y conserva su vehículo.'
      : canKeep
      ? 'Puedes transferir el vehículo de este envío o elegir uno libre.'
      : 'El vehículo de este envío sigue ocupado. Selecciona uno libre.';
    vehicle.dispatchEvent(new Event('change', { bubbles: true }));
  }

  reason.addEventListener('change', updateVehicles);
  weight.addEventListener('input', updateVehicles);
  driver.addEventListener('change', updateVehicles);
  vehicle.addEventListener('change', updatePreview);
  updateVehicles();
  reason.addEventListener('change', updateReasonHint);
  updatePreview();
  updateReasonHint();
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (!vehicle.reportValidity()) return;
    updatePreview();
    const botonConfirmar = form.querySelector('[type="submit"]');
    if (botonConfirmar) botonConfirmar.disabled = true;
    let confirmado = false;
    if (window.Swal) {
      const resultado = await window.Swal.fire({
        icon: 'question',
        title: 'Confirmar reasignación',
        text: `Nueva asignación:\n${preview.textContent}`,
        showCancelButton: true,
        confirmButtonText: 'Confirmar reasignación',
        cancelButtonText: 'Seguir revisando',
        reverseButtons: true,
        focusCancel: true,
        buttonsStyling: false,
        customClass: {
          popup: 'reassignment-confirm-popup',
          title: 'reassignment-confirm-title',
          htmlContainer: 'reassignment-confirm-message',
          confirmButton: 'btn-confirm-reassignment reassignment-confirm-button',
          cancelButton: 'btn-cancel-reassignment reassignment-cancel-button',
          actions: 'reassignment-confirm-actions'
        }
      });
      confirmado = resultado.isConfirmed;
    } else {
      confirmado = window.confirm(`Nueva asignación: ${preview.textContent}. ¿Confirmas la reasignación?`);
    }
    if (confirmado) {
      HTMLFormElement.prototype.submit.call(form);
      return;
    }
    if (botonConfirmar) botonConfirmar.disabled = false;
  });
});
