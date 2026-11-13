# Nombre provisional del tenant de una cuenta creada con Google, hasta que el
# onboarding lo reemplaza con `farm_name`. No lo escribió el usuario, así que
# el perfil no lo muestra como "Nombre de la finca / empresa".
GOOGLE_PROVISIONAL_TENANT_NAME = "Mi finca"

# Textos legales públicos y su versión vigente: la fecha de "Última actualización"
# de cada página. Es el ÚNICO lugar del backend donde viven. Cuando cambie un texto
# público hay que subir aquí su fecha en el mismo despliegue: si no, las
# aceptaciones nuevas quedan registradas con la versión anterior.
#
# Subir una versión NO vuelve a pedir la aceptación a quien ya la dio: lo que se
# le exige a una cuenta es tener una aceptación, cualquiera que sea su versión
# (`accounts.services.terms_acceptance_required`).
LEGAL_DOCUMENT_VERSIONS = {
    "terminos": "2026-07-18",  # https://terracoreapp.co/terminos/
    "privacidad": "2026-09-24",  # https://terracoreapp.co/privacidad/
    "habeas_data": "2026-05-06",  # https://terracoreapp.co/habeas-data/
}

# Los documentos que nombra la casilla del cliente ("Acepto los Términos, la
# Política de privacidad y la Política de Habeas Data"): con cada aceptación se
# guarda la versión de estos. Habeas Data entró el 2026-11-13 (decisión de la
# dueña): una constancia anterior solo trae los dos primeros y no se vuelve a pedir.
TERMS_ACCEPTANCE_DOCUMENTS = ("terminos", "privacidad", "habeas_data")
