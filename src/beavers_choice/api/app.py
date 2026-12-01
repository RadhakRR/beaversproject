"""Distribution-only API: fulfillment routes and health, no legacy workers."""
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from beavers_choice.api.fulfillment import router
from beavers_choice.config import Settings
from beavers_choice.schemas.api import ApiError
from beavers_choice.workflow.states import WorkflowError

def create_app(settings=None):
    settings = settings if settings is not None else Settings()
    settings = settings.model_copy(update={'application_profile':'fulfillment'})
    app = FastAPI(title="Beaver's Choice - Five-Agent Fulfillment")
    app.state.settings = settings
    app.include_router(router, prefix='/api')
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins,
        allow_credentials=False, allow_methods=['GET','POST'],
        allow_headers=['Content-Type','X-Fulfillment-Run','X-Fulfillment-Actor','X-Fulfillment-Roles'])
    @app.get('/api/health')
    def health(): return {'status':'ok','profile':'fulfillment'}
    @app.middleware('http')
    async def no_store(request, call_next):
        try: response = await call_next(request)
        except Exception:
            response = JSONResponse(status_code=503,content=ApiError(error_code='SERVICE_UNAVAILABLE',
                message='The service could not finish. Review initialization or retry the same action ID.').model_dump())
        response.headers['Cache-Control']='no-store'
        return response
    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return JSONResponse(status_code=422,content=ApiError(error_code='INVALID_INPUT',
            message='Check fulfillment fields and explicit confirmations.',
            fields=tuple('.'.join(str(p) for p in e['loc']) for e in error.errors())).model_dump())
    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        return JSONResponse(status_code=error.status_code,content=ApiError(
            error_code={403:'ACCESS_DENIED',404:'NOT_FOUND',422:'INVALID_INPUT'}.get(error.status_code,'REQUEST_FAILED'),
            message=str(error.detail)).model_dump())
    @app.exception_handler(WorkflowError)
    async def workflow_error(request, error):
        return JSONResponse(status_code=503,content=ApiError(error_code=error.code,message=str(error)).model_dump())
    return app
